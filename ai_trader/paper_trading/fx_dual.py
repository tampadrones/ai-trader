"""Asset-scoped FX strategy execution through internal and OANDA PAPER."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import os
from typing import Any

from .domain import AssetClass, Fill, MarketBar, OrderIntent, RiskDecision, Side, StrategyDecision, new_id
from .fx import FxConfig, FxInstrument, FxQuote
from .fx_broker import InternalFxPaperBroker
from .fx_calendar import fx_market_is_open
from .fx_risk import FxRiskConfig, FxRiskEngine
from .oanda import OandaReadOnlyClient
from .oanda_broker import OandaBrokerError, OandaPracticeBroker
from .portfolio import GlobalPortfolioRisk
from .persistence import PaperStore
from .strategy_pnl import StrategyPnlLedger


FX_STRATEGY_ID = "live_data_validation_fx"
FX_EXECUTION_MODE = "FX_DUAL_PAPER"
DEFECT_CLASSIFICATION = "MISSED_EXIT_DUE_TO_EXIT_RISK_DEFECT"


def _ensure_defect_annotation(store: PaperStore) -> dict[str, Any] | None:
    """Annotate evidentiary quality without changing historical audit events."""
    existing = store.get_state("fx_defect_round_trip_annotation")
    state = store.get_state("fx_dual_state") or {}
    matched_entries = [record for record in state.get("records", {}).values()
                       if record.get("side") == Side.BUY.value and record.get("status") == "MATCHED"]
    matched_entry = min(matched_entries, key=lambda item: item.get("bar_timestamp", ""), default=None)
    import json
    rows = store.conn.execute(
        "SELECT event_type,timestamp,payload FROM audit "
        "WHERE event_type IN ('fx_order_intent','risk_decision') ORDER BY timestamp"
    ).fetchall()
    entries, rejected = [], []
    for row in rows:
        payload = json.loads(row["payload"])
        if row["event_type"] == "fx_order_intent" and payload.get("side") == "BUY":
            entries.append(payload)
        elif (row["event_type"] == "risk_decision" and not payload.get("approved")
              and payload.get("reason") == "FX_MAX_PAIR_EXPOSURE"):
            rejected.append(payload)
    if not matched_entry or not rejected:
        return None
    entry = next((item for item in entries
                  if item.get("execution_correlation_id") == matched_entry.get("correlation_id")), {})
    entry_ts = matched_entry.get("bar_timestamp")
    def parse_ts(value: str) -> datetime:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    missed = [item for item in rejected if parse_ts(item.get("timestamp")) > parse_ts(entry_ts)]
    if not missed:
        return None
    first = min(missed, key=lambda item: item.get("timestamp", ""))
    annotation = {
        "validation_eligible": False, "performance_eligible": False,
        "defect_affected": True, "defect_classification": DEFECT_CLASSIFICATION,
        "original_entry_timestamp": entry_ts,
        "first_missed_exit_timestamp": first.get("timestamp"),
        "entry_correlation_id": matched_entry.get("correlation_id"),
        "first_missed_exit_decision_id": first.get("decision_id"),
        "annotated_at": datetime.now(timezone.utc).isoformat(),
    }
    if existing and existing.get("entry_correlation_id") == annotation["entry_correlation_id"] \
            and existing.get("first_missed_exit_timestamp") == annotation["first_missed_exit_timestamp"]:
        return existing
    store.set_state("fx_defect_round_trip_annotation", annotation)
    store.conn.commit()
    return annotation


def _ensure_validation_epoch(store: PaperStore) -> dict[str, Any] | None:
    """Create a new evidence boundary only after the FX state is flat and matched."""
    current = store.get_state("fx_validation_epoch")
    if current:
        return current
    state = store.get_state("fx_dual_state") or {}
    if float(state.get("position_units", 0.0) or 0.0) != 0.0:
        return None
    if any(item.get("status") != "MATCHED" for item in state.get("records", {}).values()):
        return None
    now = datetime.now(timezone.utc)
    epoch = {
        "epoch_id": "fx-validation-epoch-" + now.strftime("%Y%m%dT%H%M%SZ"),
        "start_timestamp": now.isoformat(), "starting_strategy_state": "FLAT",
        "starting_logical_exposure": 0.0, "starting_internal_exposure": 0.0,
        "starting_oanda_exposure": 0.0,
        "software_sha": os.getenv("AI_TRADER_GIT_SHA", "58ca931"),
        "image_id": os.getenv("AI_TRADER_IMAGE_ID", "unknown"),
        "strategy": {"strategy_id": FX_STRATEGY_ID, "instrument": "EUR_USD",
                      "fast_period": 5, "slow_period": 20, "units": 1.0,
                      "classification": "VALIDATION_ONLY"},
        "risk": {"max_units": 1, "max_pair_exposure": 1, "max_spread_pips": 3.0},
        "status": "CLEAN_ENTRY_PENDING",
    }
    store.set_state("fx_validation_epoch", epoch)
    store.conn.commit()
    return epoch


class FxValidationStrategy:
    """Fixed SMA 5/20, one-unit, long-only validation strategy."""

    strategy_id = FX_STRATEGY_ID
    classification = "VALIDATION_ONLY"

    def __init__(self, symbol: str = "EUR_USD", fast_period: int = 5, slow_period: int = 20,
                 units: float = 1.0) -> None:
        if symbol != "EUR_USD" or fast_period != 5 or slow_period != 20 or units != 1.0:
            raise ValueError("FX validation strategy parameters are fixed at EUR_USD SMA 5/20 size 1")
        self.symbol, self.fast_period, self.slow_period, self.units = symbol, fast_period, slow_period, units
        self._bars: list[MarketBar] = []
        self._previous_relationship: str | None = None
        self._last_bar_timestamp: str | None = None
        self._last_evaluation: str | None = None
        self._last_fast: float | None = None
        self._last_slow: float | None = None
        self._last_signal: str | None = None
        self._recovery_exit_emitted = False
        self._recovery_origin: dict[str, Any] | None = None
        self._evaluations = self._intents = self._holds = 0

    def bootstrap(self, bars: list[MarketBar]) -> None:
        self._bars = list(bars[-self.slow_period:])
        if self._bars:
            self._last_bar_timestamp = self._bars[-1].timestamp.isoformat()
        if len(self._bars) >= self.slow_period:
            values = [bar.close for bar in self._bars]
            self._last_fast = sum(values[-self.fast_period:]) / self.fast_period
            self._last_slow = sum(values) / self.slow_period
            self._previous_relationship = "BULLISH" if self._last_fast > self._last_slow else "BEARISH" if self._last_fast < self._last_slow else "NEUTRAL"

    def state(self) -> dict[str, Any]:
        return {
            "bars": [{**asdict(bar), "timestamp": bar.timestamp.isoformat()} for bar in self._bars],
            "previous_relationship": self._previous_relationship,
            "last_bar_timestamp": self._last_bar_timestamp,
            "last_evaluation": self._last_evaluation,
            "last_fast": self._last_fast, "last_slow": self._last_slow,
            "last_signal": self._last_signal, "evaluations": self._evaluations,
            "intents": self._intents, "holds": self._holds,
            "recovery_exit_emitted": self._recovery_exit_emitted,
            "recovery_origin": self._recovery_origin,
        }

    def restore(self, state: dict[str, Any]) -> None:
        self._bars = []
        for item in state.get("bars", []):
            item = dict(item)
            item["timestamp"] = datetime.fromisoformat(item["timestamp"])
            item["asset_class"] = AssetClass(item.get("asset_class", "FOREX"))
            self._bars.append(MarketBar(**item))
        for name in ("_previous_relationship", "_last_bar_timestamp", "_last_evaluation", "_last_signal", "_last_fast", "_last_slow"):
            setattr(self, name, state.get(name[1:]))
        self._recovery_exit_emitted = bool(state.get("recovery_exit_emitted", False))
        self._recovery_origin = state.get("recovery_origin")
        self._evaluations, self._intents, self._holds = (state.get(key, 0) for key in ("evaluations", "intents", "holds"))

    def status(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id, "classification": self.classification, "enabled": True,
            "asset_class": AssetClass.FOREX.value, "symbol": self.symbol, "timeframe": "1m",
            "fast_period": self.fast_period, "slow_period": self.slow_period,
            "sizing": "VALIDATION_ONLY_SIZE", "units": self.units,
            "current_signal": self._last_signal, "current_regime": self._previous_relationship,
            "last_evaluation": self._last_evaluation, "evaluations": self._evaluations,
            "intents": self._intents, "holds": self._holds,
        }

    def on_bar(self, bar: MarketBar, *, current_units: float, pending: bool = False,
               authoritative_regime: str | None = None,
               recovery_origin: dict[str, Any] | None = None) -> tuple[StrategyDecision, OrderIntent | None]:
        if bar.asset_class is not AssetClass.FOREX or bar.symbol != self.symbol:
            raise ValueError("FX validation strategy received an unauthorized asset or symbol")
        if self._last_bar_timestamp and bar.timestamp.isoformat() <= self._last_bar_timestamp:
            raise ValueError("FX validation strategy received duplicate or out-of-order bar")
        if self._bars and (bar.timestamp - self._bars[-1].timestamp).total_seconds() != 60:
            self._bars.clear()
            self._previous_relationship = None
        self._bars.append(bar)
        self._bars = self._bars[-self.slow_period:]
        self._last_bar_timestamp = self._last_evaluation = bar.timestamp.isoformat()
        self._evaluations += 1
        intent = None
        recovery_created = False
        decision, reason, crossover = "HOLD", "no crossover", None
        if len(self._bars) < self.slow_period:
            reason = "insufficient completed bars"
        else:
            values = [item.close for item in self._bars]
            self._last_fast = sum(values[-self.fast_period:]) / self.fast_period
            self._last_slow = sum(values) / self.slow_period
            relationship = "BULLISH" if self._last_fast > self._last_slow else "BEARISH" if self._last_fast < self._last_slow else "NEUTRAL"
            prior = self._previous_relationship
            crossover = "BULLISH_CROSS" if relationship == "BULLISH" and prior != "BULLISH" else "BEARISH_CROSS" if relationship == "BEARISH" and prior == "BULLISH" else None
            self._previous_relationship = relationship
            if crossover == "BULLISH_CROSS" and current_units == 0 and not pending:
                decision, reason = "BUY", "fixed SMA bullish crossover"
            elif crossover == "BEARISH_CROSS" and current_units > 0 and not pending:
                decision, reason = "SELL", "fixed SMA bearish crossover"
            else:
                self._holds += 1
        if (intent is None and current_units > 0 and not pending
                and authoritative_regime == "BEARISH" and not self._recovery_exit_emitted):
            decision, reason = "SELL", "recovery exit after missed bearish regime transition"
            self._recovery_exit_emitted = True
            self._recovery_origin = recovery_origin
            recovery_created = True
            intent = OrderIntent(new_id("fx-intent"), self.strategy_id, self.symbol, Side.SELL,
                                 self.units, bar.timestamp, reason, metadata={
                                     "classification": self.classification,
                                     "asset_class": "FOREX", "sizing": "VALIDATION_ONLY_SIZE",
                                     "signal_origin": "RECOVERY_EXIT",
                                     "original_bearish_transition": recovery_origin,
                                 })
            self._intents += 1
        if decision in {"BUY", "SELL"}:
            if not recovery_created:
                self._intents += 1
            self._last_signal = decision
            if intent is None:
                intent = OrderIntent(new_id("fx-intent"), self.strategy_id, self.symbol,
                                     Side.BUY if decision == "BUY" else Side.SELL, self.units,
                                     bar.timestamp, reason, metadata={
                                         "classification": self.classification, "asset_class": "FOREX",
                                         "signal_bar_id": bar.event_id, "fast_sma": self._last_fast,
                                         "slow_sma": self._last_slow, "sizing": "VALIDATION_ONLY_SIZE",
                                     })
        decision_obj = StrategyDecision(new_id("fx-decision"), self.strategy_id, self.symbol,
                                        bar.timestamp, decision, reason,
                                        intent_id=intent.intent_id if intent else None,
                                        market_inputs={"asset_class": "FOREX", "crossover": crossover,
                                                       "fast_sma": self._last_fast, "slow_sma": self._last_slow,
                                                       "completed": True, "timeframe": "1m"})
        return decision_obj, intent


class FxDualPaperExecutor:
    """One logical FX order fan-out with asset-scoped reconciliation."""

    def __init__(self, store: PaperStore, *, enabled: bool, instrument: FxInstrument,
                 client: OandaReadOnlyClient | None = None) -> None:
        self.store, self.instrument, self.enabled = store, instrument, enabled
        saved = store.get_state("fx_dual_state") or {}
        self.records: dict[str, dict[str, Any]] = saved.get("records", {})
        self.position_units = float(saved.get("position_units", 0.0))
        self.entry_run_id = saved.get("entry_run_id")
        self.safe_halt = bool(saved.get("safe_halt", False))
        self.safe_halt_reason = saved.get("safe_halt_reason")
        self.logical_count = int(saved.get("logical_count", 0))
        self.internal = InternalFxPaperBroker(store=store)
        self.strategy_pnl = StrategyPnlLedger(store)
        self.client = client
        self.oanda: OandaPracticeBroker | None = None
        if enabled:
            if client is None:
                raise ValueError("OANDA client required for FX_DUAL_PAPER")
            config = replace(FxConfig.from_env(), practice_execution_enabled=True)
            self.oanda = OandaPracticeBroker(client=client, config=config, store=store,
                                             validation_authorized=True)

    def _persist(self) -> None:
        self.store.set_state("fx_dual_state", {
            "records": self.records, "position_units": self.position_units,
            "entry_run_id": self.entry_run_id, "safe_halt": self.safe_halt,
            "safe_halt_reason": self.safe_halt_reason, "logical_count": self.logical_count,
        })
        self.store.conn.commit()

    def _halt(self, reason: str) -> None:
        self.safe_halt, self.safe_halt_reason = True, reason
        self._persist()

    def execute(self, intent: OrderIntent, bar: MarketBar, quote: FxQuote) -> dict[str, Any]:
        correlation = intent.execution_correlation_id
        if not correlation:
            raise ValueError("FX logical order requires execution correlation")
        if correlation in self.records:
            return self.records[correlation]
        if not self.enabled or self.oanda is None:
            raise OandaBrokerError("execution_disabled", "FX_DUAL_PAPER is not enabled")
        if self.safe_halt:
            raise OandaBrokerError("safe_halt", self.safe_halt_reason or "FX safe halt")
        if intent.side is Side.BUY and self.position_units != 0:
            raise OandaBrokerError("position_mismatch", "FX validation strategy is already long")
        if intent.side is Side.SELL and self.position_units <= 0:
            raise OandaBrokerError("position_mismatch", "FX validation strategy is not long")
        record = {"asset_class": "FOREX", "execution_mode": FX_EXECUTION_MODE,
                  "correlation_id": correlation, "strategy": intent.strategy_id,
                  "instrument": intent.symbol, "side": intent.side.value, "units": intent.quantity,
                  "bar_timestamp": bar.timestamp.isoformat(), "status": "SUBMITTING",
                  "internal": {}, "oanda": {}, "comparison": {}}
        self.records[correlation] = record
        self.logical_count += 1
        self._persist()
        try:
            if intent.side is Side.BUY:
                if self.oanda.preflight(intent.symbol).get("open_positions") != 0:
                    raise OandaBrokerError("account_not_clean", "OANDA EUR_USD is not clean")
                external = self.oanda.submit_market(
                    instrument=self.instrument, units=intent.quantity, quote=quote,
                    validation_id=f"fx-strategy-validation-{correlation}", run_id=correlation,
                )
                oanda_payload = external["record"]
            else:
                if not self.entry_run_id:
                    raise OandaBrokerError("trade_not_found", "FX strategy entry is not persisted")
                external = self.oanda.close_validation_trade(run_id=self.entry_run_id)
                oanda_payload = external["record"]
            record["oanda"] = {"status": external.get("state"), "entry": oanda_payload.get("entry", {}),
                                "close": oanda_payload.get("close", {}),
                                "position": external.get("position", {}),
                                "open_trades": external.get("open_trades", [])}
            internal_fill = (self.internal.submit_market(
                instrument=self.instrument, side=intent.side, units=intent.quantity,
                quote=quote, timestamp=quote.timestamp, correlation_id=correlation,
            ) if intent.side is Side.BUY else self.internal.close(
                instrument=self.instrument, quote=quote, timestamp=quote.timestamp,
                correlation_id=correlation,
            ))
            if internal_fill is None:
                raise OandaBrokerError("position_mismatch", "internal FX position was already flat")
            record["internal"] = {"status": "FILLED", "filled_units": internal_fill.quantity,
                                   "fill_price": internal_fill.price, "fill_time": internal_fill.timestamp.isoformat(),
                                   "spread_cost": internal_fill.spread_cost}
            self.strategy_pnl.record_logical(
                correlation, strategy_id=intent.strategy_id, classification="VALIDATION_ONLY",
                symbol=intent.symbol, side=intent.side, quantity=intent.quantity,
                timestamp=bar.timestamp, equity=self.internal.ledger.account.equity,
                asset_class=AssetClass.FOREX.value,
            )
            if intent.side is Side.SELL:
                annotation = self.store.get_state("fx_defect_round_trip_annotation")
                epoch = self.store.get_state("fx_validation_epoch")
                defect_entry = annotation and self.entry_run_id == annotation.get("entry_correlation_id")
                if defect_entry:
                    quality = annotation
                elif (epoch and epoch.get("status") == "VALIDATED"
                      and self.entry_run_id != epoch.get("clean_entry_correlation_id")):
                    quality = {"validation_eligible": False, "performance_eligible": False,
                               "defect_affected": False,
                               "defect_classification": "POST_VALIDATION_ACTIVITY"}
                elif epoch is None:
                    quality = {"validation_eligible": False, "performance_eligible": False,
                               "defect_affected": False,
                               "defect_classification": "PRE_EPOCH_EXECUTION"}
                else:
                    quality = {"validation_eligible": True, "performance_eligible": True,
                               "defect_affected": False, "epoch_id": epoch.get("epoch_id")}
                self.strategy_pnl.annotate_execution(correlation, **quality)
                if self.entry_run_id:
                    self.strategy_pnl.annotate_execution(self.entry_run_id, **quality)
            self.strategy_pnl.record_fill(correlation, internal_fill)
            if intent.side is Side.SELL:
                entry = self.records.get(self.entry_run_id) or next(
                    (item for item in self.records.values()
                     if item.get("side") == Side.BUY.value and item.get("status") == "MATCHED"), None)
                entry_record = entry or {}
                entry_fill = entry_record.get("internal", {})
                entry_oanda = entry_record.get("oanda", {}).get("entry", {})
                close_oanda = record.get("oanda", {}).get("close", {})
                self.strategy_pnl.record_asset_trade(
                    trade_id=f"fx-round-trip-{self.entry_run_id or correlation}",
                    strategy_id=intent.strategy_id, asset_class=AssetClass.FOREX.value,
                    instrument=intent.symbol, units=intent.quantity,
                    entry_price=float(entry_fill.get("fill_price", entry_oanda.get("fill_price", 0))),
                    exit_price=float(internal_fill.price),
                    realized_pnl=float(close_oanda.get("realized_pnl", 0) or 0),
                    spread_cost=float(entry_fill.get("spread_cost", 0) or 0) + float(internal_fill.spread_cost),
                    entry_timestamp=datetime.fromisoformat(entry_fill.get("fill_time", bar.timestamp.isoformat())),
                    exit_timestamp=internal_fill.timestamp,
                    validation_eligible=bool(quality.get("validation_eligible", True)) if intent.side is Side.SELL else True,
                    performance_eligible=bool(quality.get("performance_eligible", True)) if intent.side is Side.SELL else True,
                    defect_affected=bool(quality.get("defect_affected", False)) if intent.side is Side.SELL else False,
                    defect_classification=quality.get("defect_classification") if intent.side is Side.SELL else None,
                    epoch_id=quality.get("epoch_id") if intent.side is Side.SELL else None,
                )
            self.position_units = intent.quantity if intent.side is Side.BUY else 0.0
            self.entry_run_id = correlation if intent.side is Side.BUY else None
            record["status"] = "MATCHED"
            record["comparison"] = self._comparison(record, intent.side)
            if not record["comparison"]["semantic_match"]:
                self._halt("FX_SEMANTIC_RECONCILIATION_MISMATCH")
            self._persist()
            return record
        except Exception as exc:
            record["status"] = "FAILED"
            record["error"] = type(exc).__name__
            self._halt(f"FX_EXECUTION_FAILURE:{type(exc).__name__}")
            raise

    @staticmethod
    def _comparison(record: dict[str, Any], side: Side) -> dict[str, Any]:
        internal = record["internal"]
        oanda = record["oanda"]
        oanda_fill = (oanda.get("entry") if side is Side.BUY else oanda.get("close")) or {}
        oanda_units = abs(float(oanda_fill.get("units", 0) or 0))
        internal_units = float(internal.get("filled_units", 0))
        internal_price = float(internal.get("fill_price", 0))
        oanda_price = float(oanda_fill.get("fill_price", 0) or 0)
        semantic = abs(oanda_units - internal_units) <= 1e-9 and oanda_units > 0
        if side is Side.SELL:
            semantic = semantic and not oanda.get("open_trades")
        return {"units_difference": internal_units - oanda_units,
                "price_difference": oanda_price - internal_price if oanda_price else None,
                "fill_time": oanda_fill.get("timestamp"), "semantic_match": semantic,
                "status": "MATCHED" if semantic else "MISMATCH"}

    def status(self) -> dict[str, Any]:
        matched = sum(item.get("status") == "MATCHED" for item in self.records.values())
        mismatches = sum(item.get("comparison", {}).get("status") == "MISMATCH" for item in self.records.values())
        completed_round_trips = 0
        open_round_trip = False
        for item in self.records.values():
            if item.get("status") != "MATCHED":
                continue
            if item.get("side") == Side.BUY.value:
                open_round_trip = True
            elif item.get("side") == Side.SELL.value and open_round_trip:
                completed_round_trips += 1
                open_round_trip = False
        latest = list(self.records.values())[-1] if self.records else {}
        latest_position = latest.get("oanda", {}).get("position", {})
        oanda_position_units = sum(float(latest_position.get(key, {}).get("units", 0) or 0)
                                   for key in ("long", "short")) if isinstance(latest_position, dict) else 0.0
        return {"asset_class": "FOREX", "execution_mode": FX_EXECUTION_MODE,
                "enabled": self.enabled, "strategy_position_units": self.position_units,
                "internal": {**self.internal.status(), "orders": len(self.internal.fills),
                              "fills": len(self.internal.fills)},
                "oanda": {"provider": "OANDA", "environment": "PRACTICE",
                           "external_execution_enabled": False, "health": "RUNNING" if self.enabled else "DISABLED",
                           "orders": len(self.records), "fills": len(self.records),
                           "position_units": oanda_position_units,
                           "open_trades": len(latest.get("oanda", {}).get("open_trades", [])),
                           "pending_orders": 0},
                "reconciliation": {"logical_orders": len(self.records),
                                    "completed_round_trips": completed_round_trips,
                                    "matched": matched,
                                    "pending": sum(item.get("status") == "SUBMITTING" for item in self.records.values()),
                                    "mismatches": mismatches, "duplicate_executions": 0},
                "safe_halt": self.safe_halt, "safe_halt_reason": self.safe_halt_reason,
                "records": list(self.records.values())}


class FxDualPaperRuntime:
    """OANDA M1 completed-candle runtime for the one validation strategy."""

    def __init__(self, store: PaperStore, *, client: OandaReadOnlyClient, enabled: bool,
                 poll_seconds: int = 30) -> None:
        self.store, self.client, self.enabled = store, client, enabled
        self.poll_seconds = max(15, poll_seconds)
        metadata = client.account_instruments(("EUR_USD",))
        if not metadata:
            raise ValueError("EUR_USD metadata unavailable")
        self.instrument = metadata[0]
        self.global_risk = GlobalPortfolioRisk()
        self.strategy = FxValidationStrategy(units=self.instrument.minimum_trade_size)
        saved_strategy = store.get_state("fx_dual_strategy")
        if saved_strategy:
            self.strategy.restore(saved_strategy)
        self.executor = FxDualPaperExecutor(store, enabled=enabled, instrument=self.instrument, client=client)
        self.validation_epoch = _ensure_validation_epoch(store)
        if self.validation_epoch and self.validation_epoch.get("status") == "CLEAN_ENTRY_PENDING":
            start = self.validation_epoch.get("start_timestamp", "")
            clean_entry = next((record for record in self.executor.records.values()
                                if record.get("side") == Side.BUY.value
                                and record.get("status") == "MATCHED"
                                and record.get("bar_timestamp", "") >= start), None)
            if clean_entry:
                self.validation_epoch.update({"status": "CLEAN_EXIT_PENDING",
                                              "clean_entry_timestamp": clean_entry.get("bar_timestamp"),
                                              "clean_entry_correlation_id": clean_entry.get("correlation_id")})
                store.set_state("fx_validation_epoch", self.validation_epoch)
                store.conn.commit()
        self.defect_annotation = _ensure_defect_annotation(store)
        if self.defect_annotation:
            pnl = self.executor.strategy_pnl
            epoch_start = (self.validation_epoch or {}).get("start_timestamp", "")
            defect_entry = self.defect_annotation.get("entry_correlation_id")
            clean_entry = (self.validation_epoch or {}).get("clean_entry_correlation_id")
            for trade in pnl.data.get("asset_trades", []):
                if trade.get("asset_class") == "FOREX":
                    entry_corr = trade.get("trade_id", "").removeprefix("fx-round-trip-")
                    entry_record = self.executor.records.get(entry_corr, {})
                    exit_corr = next((corr for corr, record in self.executor.records.items()
                                      if corr != entry_corr and record.get("side") == Side.SELL.value
                                      and record.get("status") == "MATCHED"
                                      and record.get("bar_timestamp", "") >= entry_record.get("bar_timestamp", "")), None)
                    exit_record = self.executor.records.get(exit_corr, {})
                    entry_fill = entry_record.get("internal", {})
                    exit_fill = exit_record.get("internal", {})
                    if entry_fill and exit_fill:
                        entry_time = entry_fill.get("fill_time")
                        exit_time = exit_fill.get("fill_time")
                        pnl.update_asset_trade(trade["trade_id"],
                                               entry_price=float(entry_fill.get("fill_price", trade["entry_price"])),
                                               entry_timestamp=entry_time,
                                               exit_price=float(exit_fill.get("fill_price", trade["exit_price"])),
                                               exit_timestamp=exit_time,
                                               holding_seconds=(datetime.fromisoformat(exit_time) -
                                                                 datetime.fromisoformat(entry_time)).total_seconds(),
                                               spread_cost=float(entry_fill.get("spread_cost", 0.0)) +
                                                           float(exit_fill.get("spread_cost", 0.0)))
                    if trade["trade_id"] == f"fx-round-trip-{defect_entry}":
                        pnl.annotate_asset_trade(trade["trade_id"], **self.defect_annotation)
                    elif self.validation_epoch and self.validation_epoch.get("status") == "VALIDATED" \
                            and entry_corr == clean_entry:
                        pnl.annotate_asset_trade(
                            trade["trade_id"], validation_eligible=True, performance_eligible=True,
                            defect_affected=False, defect_classification=None,
                            epoch_id=self.validation_epoch.get("epoch_id"),
                        )
                    elif self.validation_epoch is None or entry_corr != clean_entry:
                        pnl.annotate_asset_trade(
                            trade["trade_id"], validation_eligible=False, performance_eligible=False,
                            defect_affected=False,
                            defect_classification=("POST_VALIDATION_ACTIVITY" if self.validation_epoch and
                                                   trade.get("entry_timestamp", "") >= epoch_start
                                                   else "PRE_EPOCH_EXECUTION"),
                        )
            entry_corr = self.defect_annotation.get("entry_correlation_id")
            old_sell_corr = None
            seen_old_entry = False
            for corr, record in self.executor.records.items():
                if corr == entry_corr:
                    seen_old_entry = True
                elif seen_old_entry and record.get("side") == Side.SELL.value:
                    old_sell_corr = corr
                    break
            if entry_corr:
                pnl.annotate_execution(entry_corr, **self.defect_annotation)
            for corr, record in self.executor.records.items():
                if record.get("side") == Side.SELL.value:
                    if corr == old_sell_corr:
                        pnl.annotate_execution(corr, **self.defect_annotation)
                    elif (self.validation_epoch and self.validation_epoch.get("status") == "VALIDATED"
                          and corr in {clean_entry, self.validation_epoch.get("clean_exit_correlation_id")}):
                        pnl.annotate_execution(corr, validation_eligible=True,
                                               performance_eligible=True, defect_affected=False,
                                               defect_classification=None,
                                               epoch_id=self.validation_epoch.get("epoch_id"))
                    elif self.validation_epoch is None or corr not in {clean_entry, self.validation_epoch.get("clean_exit_correlation_id")}:
                        pnl.annotate_execution(corr, validation_eligible=False,
                                               performance_eligible=False, defect_affected=False,
                                               defect_classification=("POST_VALIDATION_ACTIVITY" if self.validation_epoch and
                                                                      record.get("bar_timestamp", "") >= epoch_start
                                                                      else "PRE_EPOCH_EXECUTION"))
            for corr, record in self.executor.records.items():
                if corr in {entry_corr, old_sell_corr, clean_entry,
                            self.validation_epoch.get("clean_exit_correlation_id") if self.validation_epoch else None}:
                    continue
                pnl.annotate_execution(corr, validation_eligible=False, performance_eligible=False,
                                       defect_affected=False,
                                       defect_classification=("POST_VALIDATION_ACTIVITY" if self.validation_epoch and
                                                              record.get("bar_timestamp", "") >= epoch_start
                                                              else "PRE_EPOCH_EXECUTION"))
            self.store.conn.commit()
        self.risk = FxRiskEngine(FxRiskConfig(max_units=1, max_pair_exposure=1,
                                              max_gross_exposure=2_000, max_net_exposure=2_000,
                                              max_concurrent_positions=1, max_spread_pips=3))
        self.watermark = store.get_state("fx_dual_watermark")
        self.lifecycle, self.connected, self.last_error, self.last_success = "STOPPED", False, None, None
        self.bars_received = self.bars_deduplicated = self.incomplete_bars_skipped = 0
        self.last_quote: dict[str, Any] = {}
        self.account_summary_data: dict[str, Any] = {}
        self._stop = __import__("threading").Event()
        self._thread = None

    @classmethod
    def from_environment(cls, store: PaperStore, *, enabled: bool) -> "FxDualPaperRuntime":
        config = FxConfig.from_env()
        return cls(store, client=OandaReadOnlyClient(config=config), enabled=enabled)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self.lifecycle = "STARTING"
        self._stop.clear()
        self._thread = __import__("threading").Thread(target=self._run, name="oanda-fx-dual-paper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.lifecycle = "STOPPED"

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception as exc:
                self.lifecycle, self.connected, self.last_error = "DEGRADED", False, type(exc).__name__
            self._stop.wait(self.poll_seconds)

    def refresh(self) -> None:
        candles = self.client.candles("EUR_USD", granularity="M1", count=40)
        quotes = self.client.pricing(("EUR_USD",))
        account = self.client.account_summary()
        if not quotes:
            raise OandaBrokerError("pricing_unavailable", "EUR_USD quote unavailable")
        quote = quotes[0]
        self.last_quote = {"instrument": quote.instrument, "bid": quote.bid, "ask": quote.ask,
                           "midpoint": quote.midpoint, "spread": quote.spread,
                           "spread_pips": quote.spread_pips(self.instrument),
                           "timestamp": quote.timestamp.isoformat(),
                           "fresh": (datetime.now(timezone.utc) - quote.timestamp).total_seconds() <= 30}
        self.connected, self.lifecycle, self.last_error = True, "RUNNING", None
        self.account_summary_data = {
            key: account.get(key) for key in
            ("currency", "balance", "NAV", "marginAvailable", "marginUsed", "openTradeCount", "pendingOrderCount")
            if key in account
        }
        self.last_success = datetime.now(timezone.utc).isoformat()
        if os.getenv("RETIRE_VALIDATION_STRATEGIES", "false").lower() == "true":
            self._retire_validation_exposure(quote)
            # Retirement is a terminal execution lifecycle.  The one-shot
            # close above is allowed to reduce exposure, but no subsequent
            # historical/current candle may create a new validation order.
            self._persist_runtime()
            return
        if self.watermark is None:
            complete = [c for c in candles if c.complete]
            bars = [self._bar(c) for c in complete]
            for bar in bars:
                self._persist_bar(bar)
            self.strategy.bootstrap(bars)
            self.watermark = bars[-1].timestamp.isoformat() if bars else None
            self._persist_runtime()
            return
        for candle in candles:
            if not candle.complete:
                self.incomplete_bars_skipped += 1
                continue
            bar = self._bar(candle)
            if self.watermark and bar.timestamp.isoformat() <= self.watermark:
                self.bars_deduplicated += 1
                continue
            if self._persist_bar(bar):
                self._process(bar, quote)
            self.watermark = bar.timestamp.isoformat()
            self._persist_runtime()

    def _retire_validation_exposure(self, quote: FxQuote) -> None:
        """One-shot, audited risk-reducing close for retired validation exposure."""
        lifecycle = self.store.get_state("strategy_lifecycle") or {}
        lifecycle.update({"live_data_validation": "VALIDATION_COMPLETE",
                          "live_data_validation_fx": "VALIDATION_COMPLETE"})
        self.store.set_state("strategy_lifecycle", lifecycle)
        prior_retirement = self.store.get_state("fx_retirement_close") or {}
        # A previous NOT_REQUIRED marker must not strand exposure that was
        # created by a lifecycle-enforcement regression after that marker.
        # Terminal completed/blocked/failed outcomes remain idempotent.
        if prior_retirement and prior_retirement.get("status") != "NOT_REQUIRED":
            return
        if abs(self.executor.position_units) == 0:
            self.store.set_state("fx_retirement_close", {"status": "NOT_REQUIRED", "timestamp": quote.timestamp.isoformat()})
            self.store.conn.commit()
            return
        internal_units = float(self.executor.internal.ledger.positions.get(self.instrument.instrument).quantity
                               if self.executor.internal.ledger.positions.get(self.instrument.instrument) else 0.0)
        oanda_position = self.executor.oanda._position(self.instrument.instrument) if self.executor.oanda else {}
        oanda_units = float(oanda_position.get("long", {}).get("units", 0) or 0) + float(oanda_position.get("short", {}).get("units", 0) or 0)
        open_trades = self.executor.oanda._open_trades(self.instrument.instrument) if self.executor.oanda else []
        pending = [item for item in self.executor.oanda.client.pending_orders() if item.get("instrument") == self.instrument.instrument] if self.executor.oanda else []
        matched = all(record.get("status") == "MATCHED" for record in self.executor.records.values())
        if not (self.executor.position_units == 1 and internal_units == 1 and oanda_units == 1 and len(open_trades) == 1 and not pending and matched):
            self.executor._halt("FX_RETIREMENT_PRECONDITION_MISMATCH")
            self.store.set_state("fx_retirement_close", {"status": "BLOCKED", "reason": "FX_RETIREMENT_PRECONDITION_MISMATCH", "timestamp": quote.timestamp.isoformat()})
            self.store.conn.commit()
            return
        now = datetime.now(timezone.utc)
        correlation = "fx-retire-" + __import__("hashlib").sha256((self.instrument.instrument + "|STRATEGY_RETIREMENT").encode()).hexdigest()[:24]
        intent = OrderIntent(new_id("retirement-intent"), FX_STRATEGY_ID, self.instrument.instrument, Side.SELL, 1.0, now,
                             "strategy_retirement_close", metadata={"execution_reason": "STRATEGY_RETIREMENT", "strategy_lifecycle": "VALIDATION_COMPLETE", "validation_eligible": False, "performance_eligible": False}, execution_correlation_id=correlation)
        decision = StrategyDecision(new_id("retirement-decision"), FX_STRATEGY_ID, self.instrument.instrument, now, "FLAT", "strategy_retirement_close", intent_id=intent.intent_id, market_inputs={"bid": quote.bid, "ask": quote.ask}, execution_correlation_id=correlation)
        bar = MarketBar(self.instrument.instrument, quote.timestamp, quote.midpoint, quote.ask, quote.bid, quote.midpoint, 0, AssetClass.FOREX)
        approved, reason = self.risk.evaluate(instrument=self.instrument, quote=quote, units=1.0, current_pair_units=1.0, now=now, provider_degraded=not self.connected, reduces_exposure=True)
        risk = RiskDecision(new_id("retirement-risk"), intent.intent_id, now, approved, reason, limits=asdict(self.risk.config), execution_correlation_id=correlation)
        for event_id, event_type, payload in ((decision.decision_id, "strategy_decision", decision), (intent.intent_id, "fx_order_intent", intent), (risk.decision_id, "risk_decision", risk)):
            self.store.save_event(event_id, event_type, now.isoformat(), asdict(payload))
        if not approved:
            self.store.set_state("fx_retirement_close", {"status": "REJECTED", "reason": reason, "timestamp": now.isoformat()})
            self.store.conn.commit()
            return
        self.store.save_event("approved:" + correlation, "approved_logical_order", now.isoformat(), {"execution_correlation_id": correlation, "reason": "STRATEGY_RETIREMENT"})
        try:
            record = self.executor.execute(intent, bar, quote)
            self.store.set_state("fx_retirement_close", {"status": "COMPLETED", "classification": "POST_VALIDATION_RETIREMENT_EXECUTION", "execution_correlation_id": correlation, "timestamp": now.isoformat(), "record": record})
        except Exception as exc:
            self.store.set_state("fx_retirement_close", {"status": "FAILED", "reason": type(exc).__name__, "timestamp": now.isoformat()})
            self.executor._halt("FX_RETIREMENT_EXECUTION_FAILURE:" + type(exc).__name__)
        self.store.conn.commit()

    def _bar(self, candle) -> MarketBar:
        ohlc = candle.midpoint_ohlc or candle.bid_ohlc or candle.ask_ohlc
        return MarketBar(candle.instrument, candle.timestamp, ohlc["o"], ohlc["h"], ohlc["l"], ohlc["c"],
                         candle.volume, AssetClass.FOREX)

    def _persist_bar(self, bar: MarketBar) -> bool:
        self.bars_received += 1
        return self.store.save_market_bar(
            f"oanda:{bar.symbol}:M1:{bar.timestamp.isoformat()}", bar.symbol, bar.timestamp.isoformat(),
            {"bar": asdict(bar), "provider": "oanda", "interval": "M1", "asset_class": "FOREX"},
            datetime.now(timezone.utc).isoformat(),
        )

    def _process(self, bar: MarketBar, quote: FxQuote) -> None:
        if not fx_market_is_open(quote.timestamp) or not self.last_quote.get("fresh"):
            self.store.set_state("fx_dual_halt_reason", "FX_SESSION_OR_STALE_QUOTE")
            self.store.conn.commit()
            return
        recovery = self._authoritative_recovery_context()
        decision, intent = self.strategy.on_bar(
            bar, current_units=self.executor.position_units,
            authoritative_regime=recovery["regime"] if recovery else None,
            recovery_origin=recovery["origin"] if recovery else None,
        )
        if intent is None:
            self.store.save_event(decision.decision_id, "strategy_decision", bar.timestamp.isoformat(), asdict(decision))
            self.store.set_state("fx_dual_strategy", self.strategy.state())
            self.store.conn.commit()
            return
        correlation = "fx-exec-" + __import__("hashlib").sha256(
            (f"{intent.strategy_id}|{intent.symbol}|{intent.side.value}|{bar.timestamp.isoformat()}"
             if intent.metadata.get("signal_origin") != "RECOVERY_EXIT" else
             f"{intent.strategy_id}|{intent.symbol}|RECOVERY_EXIT|{intent.metadata.get('original_bearish_transition', {}).get('timestamp')}").encode()
        ).hexdigest()[:24]
        intent = replace(intent, execution_correlation_id=correlation,
                         metadata={**intent.metadata, "execution_correlation_id": correlation})
        decision = replace(decision, intent_id=intent.intent_id, execution_correlation_id=correlation)
        self.store.save_event(decision.decision_id, "strategy_decision", bar.timestamp.isoformat(), asdict(decision))
        approved, reason = self.risk.evaluate(
            instrument=self.instrument, quote=quote, units=intent.quantity,
            current_pair_units=self.executor.position_units,
            concurrent_positions=1 if self.executor.position_units > 0 and intent.side is Side.BUY else 0,
            now=datetime.now(timezone.utc), provider_degraded=not self.connected,
            reduces_exposure=intent.side is Side.SELL,
        )
        if approved:
            approved, reason = self._evaluate_global_risk(intent, quote)
        risk = RiskDecision(new_id("fx-risk"), intent.intent_id, bar.timestamp, approved, reason,
                            limits=asdict(self.risk.config), execution_correlation_id=correlation)
        self.store.save_event(risk.decision_id, "risk_decision", bar.timestamp.isoformat(), asdict(risk))
        self.store.save_event(intent.intent_id, "fx_order_intent", bar.timestamp.isoformat(), asdict(intent))
        if approved:
            self.executor.execute(intent, bar, quote)
            epoch = self.store.get_state("fx_validation_epoch")
            if (epoch and epoch.get("status") != "VALIDATED"
                    and bar.timestamp.isoformat() >= epoch.get("start_timestamp", "")):
                if intent.side is Side.BUY and intent.metadata.get("signal_origin") != "RECOVERY_EXIT":
                    epoch.update({"status": "CLEAN_EXIT_PENDING", "clean_entry_timestamp": bar.timestamp.isoformat(),
                                  "clean_entry_correlation_id": correlation})
                elif intent.side is Side.SELL and intent.metadata.get("signal_origin") != "RECOVERY_EXIT":
                    epoch.update({"status": "VALIDATED", "clean_exit_timestamp": bar.timestamp.isoformat(),
                                  "clean_exit_correlation_id": correlation})
                self.store.set_state("fx_validation_epoch", epoch)
        else:
            self.store.set_state("fx_dual_last_risk_rejection", reason)
        self.store.set_state("fx_dual_strategy", self.strategy.state())
        self.store.conn.commit()

    def _authoritative_recovery_context(self) -> dict[str, Any] | None:
        """Reconcile the current regime from persisted canonical bars after gaps/restarts."""
        bars = self.store.all_market_bars(self.instrument.instrument)
        window: list[MarketBar] = []
        previous: str | None = None
        first_bearish: dict[str, Any] | None = None
        state = self.store.get_state("fx_dual_state") or {}
        entry_timestamp = next((record.get("bar_timestamp") for record in state.get("records", {}).values()
                                if record.get("side") == Side.BUY.value and record.get("status") == "MATCHED"), None)
        for bar in bars:
            if window and (bar.timestamp - window[-1].timestamp).total_seconds() != 60:
                window, previous = [], None
            window.append(bar)
            window = window[-self.strategy.slow_period:]
            if len(window) < self.strategy.slow_period:
                continue
            values = [item.close for item in window]
            fast = sum(values[-self.strategy.fast_period:]) / self.strategy.fast_period
            slow = sum(values) / self.strategy.slow_period
            relationship = "BULLISH" if fast > slow else "BEARISH" if fast < slow else "EQUAL"
            if (first_bearish is None and relationship == "BEARISH"
                    and previous in {"BULLISH", "EQUAL"}):
                if entry_timestamp is None or bar.timestamp.isoformat() > entry_timestamp:
                    first_bearish = {"timestamp": bar.timestamp.isoformat(), "signal_bar_id": bar.event_id,
                                     "previous_relationship": previous, "fast_sma": fast, "slow_sma": slow}
            previous = relationship
        if previous != "BEARISH":
            return None
        return {"regime": previous, "origin": first_bearish}

    def _evaluate_global_risk(self, intent: OrderIntent, quote: FxQuote) -> tuple[bool, str]:
        ledger = self.store.get_state("ledger") or {"positions": {}}
        spy = ledger.get("positions", {}).get("SPY", {})
        spy_units = float(spy.get("quantity", 0.0) or 0.0)
        spy_price = float(spy.get("market_price", 0.0) or 0.0)
        current_fx = float(self.executor.position_units)
        proposed_fx = current_fx + intent.side.sign * intent.quantity
        equity_exposure = abs(spy_units * spy_price)
        fx_exposure = abs(proposed_fx * quote.midpoint)
        pnl = self.store.get_state("strategy_pnl_ledger") or {}
        strategies = pnl.get("strategies", {})
        realized = sum(float(item.get("realized_pnl", 0.0) or 0.0) for item in strategies.values())
        return self.global_risk.evaluate(
            gross_exposure=equity_exposure + fx_exposure,
            net_exposure=spy_units * spy_price + proposed_fx * quote.midpoint,
            asset_class="FOREX", asset_exposure=fx_exposure,
            strategy_exposure=fx_exposure,
            concurrent_positions=int(bool(spy_units)) + int(bool(proposed_fx) and not bool(current_fx)),
            daily_realized_pnl=realized, drawdown=max(0.0, -realized),
            reference_equity=float((self.store.get_state("portfolio_config") or {}).get(
                "reference_equity", 100_000.0)),
        )

    def _persist_runtime(self) -> None:
        self.store.set_state("fx_dual_watermark", self.watermark)
        self.store.set_state("fx_dual_strategy", self.strategy.state())
        self.store.conn.commit()

    def status(self) -> dict[str, Any]:
        return {"asset_class": "FOREX", "provider": "OANDA", "environment": "PRACTICE",
                "execution_mode": FX_EXECUTION_MODE if self.enabled else "INTERNAL_PAPER",
                "external_execution_enabled": False, "lifecycle": self.lifecycle,
                "connected": self.connected, "authenticated": self.connected,
                "account": dict(self.account_summary_data),
                "account_selected": bool(self.client.account_id), "instrument": self.instrument.__dict__,
                "quote": self.last_quote, "strategy": self.strategy.status(),
                "executor": self.executor.status(), "halt": self.executor.safe_halt,
                "halt_reason": self.executor.safe_halt_reason,
                "bars_received": self.bars_received, "bars_deduplicated": self.bars_deduplicated,
                "incomplete_bars_skipped": self.incomplete_bars_skipped, "last_success": self.last_success,
                "read_only_provider": False if self.enabled else True,
                "endpoint": self.client.config.rest_base_url,
                "stream_endpoint": self.client.config.stream_base_url}
