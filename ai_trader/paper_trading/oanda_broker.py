"""Explicitly authorized, isolated OANDA PRACTICE broker validation.

This broker is not wired into strategy routing.  A caller must construct it
with ``validation_authorized=True`` and a config whose execution flag is true;
the durable server configuration remains read-only/disabled.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, build_opener

from .fx import FxConfig, FxInstrument, FxQuote, validate_oanda_endpoint
from .oanda import OandaClientError, OandaReadOnlyClient, _PracticeRedirectHandler
from .persistence import PaperStore


class OandaBrokerSafetyError(RuntimeError):
    pass


class OandaBrokerError(RuntimeError):
    def __init__(self, category: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.status = status


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: ("<redacted>" if key.lower() in {"accountid", "account_id", "token"} else _redact(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class OandaPracticeBroker:
    """One-shot isolated PAPER lifecycle broker; never a strategy broker."""

    STATE_KEY = "fx_broker_validation"

    def __init__(self, *, client: OandaReadOnlyClient | None = None,
                 config: FxConfig | None = None, store: PaperStore | None = None,
                 validation_authorized: bool = False) -> None:
        self.config = config or FxConfig.from_env()
        if self.config.environment != "PRACTICE" or not self.config.practice_execution_enabled:
            raise OandaBrokerSafetyError("FX_EXTERNAL_EXECUTION_DISABLED")
        if not validation_authorized:
            raise OandaBrokerSafetyError("FX_VALIDATION_AUTHORIZATION_REQUIRED")
        validate_oanda_endpoint(self.config.rest_base_url)
        self.client = client or OandaReadOnlyClient(config=self.config)
        if not self.client.account_id:
            raise OandaBrokerSafetyError("OANDA_ACCOUNT_ID_REQUIRED")
        self.store = store
        self.data = store.get_state(self.STATE_KEY) if store else None
        self.data = self.data or {"validations": {}}
        self._opener = build_opener(_PracticeRedirectHandler())

    def _persist(self) -> None:
        if self.store:
            self.store.set_state(self.STATE_KEY, _redact(self.data))
            self.store.conn.commit()

    def _request(self, resource: str, *, method: str = "GET", body: dict[str, Any] | None = None,
                 params: dict[str, Any] | None = None) -> dict[str, Any]:
        base = validate_oanda_endpoint(self.config.rest_base_url)
        if not resource.startswith("/") or resource.startswith("//"):
            raise OandaBrokerSafetyError("FX_EXTERNAL_EXECUTION_DISABLED")
        url = base + resource
        parsed = urlparse(url)
        if parsed.hostname != "api-fxpractice.oanda.com" or parsed.scheme != "https":
            raise OandaBrokerSafetyError("FX_EXTERNAL_EXECUTION_DISABLED")
        if params:
            url += "?" + urlencode(params, doseq=True)
        request = Request(url, method=method, headers={
            "Authorization": "Bearer " + self.client._token,
            "Accept-Datetime-Format": "RFC3339",
            "Content-Type": "application/json",
        }, data=json.dumps(body).encode() if body is not None else None)
        try:
            with self._opener.open(request, timeout=self.client.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            category = {401: "authentication", 403: "forbidden", 404: "not_found", 429: "rate_limit"}.get(exc.code, "http_error")
            raise OandaBrokerError(category, f"OANDA HTTP {exc.code}", exc.code) from None
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OandaBrokerError("network", "OANDA broker request failed") from exc

    def account_summary(self) -> dict[str, Any]:
        return self.client.account_summary()

    def preflight(self, instrument: str = "EUR_USD") -> dict[str, Any]:
        summary = self.account_summary()
        instruments = {item.instrument: item for item in self.client.account_instruments((instrument,))}
        metadata = instruments.get(instrument)
        if metadata is None or not metadata.tradeable:
            raise OandaBrokerError("instrument_unavailable", "instrument is not tradeable")
        positions = self._position(instrument)
        trades = self._open_trades(instrument)
        pending = [item for item in self.client.pending_orders() if item.get("instrument") == instrument]
        if positions.get("long", {}).get("units", "0") not in {"0", 0} or positions.get("short", {}).get("units", "0") not in {"0", 0} or trades or pending:
            raise OandaBrokerError("account_not_clean", "validation instrument account state is not clean")
        return {"environment": "PRACTICE", "instrument": metadata.__dict__,
                "account_currency": summary.get("currency"),
                "balance": summary.get("balance"), "NAV": summary.get("NAV"),
                "margin_available": summary.get("marginAvailable"),
                "open_positions": 0, "open_trades": 0, "pending_orders": 0}

    def dry_run_request(self, *, instrument: str, units: float, validation_id: str) -> dict[str, Any]:
        if units <= 0 or not (
            validation_id.startswith("fx-broker-validation-")
            or validation_id.startswith("fx-strategy-validation-")
        ):
            raise ValueError("invalid isolated validation request")
        return {"order": {"instrument": instrument, "units": str(int(units)), "type": "MARKET",
                            "timeInForce": "FOK", "positionFill": "DEFAULT",
                            "clientExtensions": {"id": validation_id, "tag": "BROKER_VALIDATION"}}}

    def submit_market(self, *, instrument: FxInstrument, units: float, quote: FxQuote,
                      validation_id: str, run_id: str) -> dict[str, Any]:
        if os.getenv("OANDA_PRACTICE_EXECUTION_ENABLED", "false").lower() == "true":
            # The durable switch must remain false; authorization is supplied
            # only by this in-memory validation object.
            raise OandaBrokerSafetyError("DURABLE_FX_EXECUTION_SWITCH_MUST_REMAIN_FALSE")
        record = self.data["validations"].setdefault(run_id, {
            "run_id": run_id, "validation_id": validation_id, "instrument": instrument.instrument,
            "units": float(units), "side": "BUY", "submitted_at": None, "state": "NOT_SUBMITTED",
            "classification": "BROKER_VALIDATION" if validation_id.startswith("fx-broker-validation-")
            else "VALIDATION_ONLY",
            "order_id": None, "trade_id": None, "transactions": [], "entry": {}, "close": {},
        })
        if record.get("order_id") or record.get("state") in {"FILLED", "CLOSED", "ACCEPTED"}:
            return self.reconcile(run_id)
        if record.get("state") == "UNKNOWN":
            state = self.reconcile(run_id)
            if not state["record"].get("order_id"):
                raise OandaBrokerError("ambiguous_submission", "submission outcome remains unknown; no retry issued")
            return state
        if record.get("state") == "REJECTED":
            raise OandaBrokerError(record.get("error_category", "rejected"), "validation submission was rejected")
        body = self.dry_run_request(instrument=instrument.instrument, units=units, validation_id=validation_id)
        record["request"] = body
        record["submitted_at"] = datetime.now(timezone.utc).isoformat()
        self._persist()
        try:
            response = self._request(f"/accounts/{self.client.account_id}/orders", method="POST", body=body)
        except OandaBrokerError as exc:
            record["state"] = "UNKNOWN" if exc.category == "network" else "REJECTED"
            record["error_category"] = exc.category
            self._persist()
            if exc.category == "network":
                state = self.reconcile(run_id)
                if not state["record"].get("order_id"):
                    raise OandaBrokerError("ambiguous_submission", "submission outcome remains unknown; no retry issued")
                return state
            raise
        record["raw_submit"] = _redact(response)
        transaction = response.get("orderCreateTransaction", {})
        fill = response.get("orderFillTransaction", {})
        record["order_id"] = transaction.get("id")
        record["transactions"] = response.get("relatedTransactionIDs", [])
        record["entry"] = {"fill_price": fill.get("price"), "units": fill.get("units"),
                            "transaction_id": fill.get("id"), "trade_id": (fill.get("tradeOpened") or {}).get("tradeID"),
                            "timestamp": fill.get("time")}
        record["trade_id"] = record["entry"].get("trade_id")
        record["state"] = "FILLED" if record["trade_id"] else "ACCEPTED"
        self._persist()
        return self.reconcile(run_id)

    def close_validation_trade(self, *, run_id: str) -> dict[str, Any]:
        record = self.data["validations"].get(run_id)
        if not record or not record.get("trade_id"):
            raise OandaBrokerError("trade_not_found", "validation trade is not known")
        if record.get("state") == "CLOSED":
            return self.reconcile(run_id)
        response = self._request(f"/accounts/{self.client.account_id}/trades/{record['trade_id']}/close",
                                 method="PUT", body={"units": str(record["units"])})
        record["raw_close"] = _redact(response)
        transaction = response.get("orderFillTransaction", {}) or response.get("tradesClosed", [{}])[0]
        record["close"] = {"fill_price": transaction.get("price"), "units": transaction.get("units"),
                            "transaction_id": transaction.get("id"), "timestamp": transaction.get("time"),
                            "realized_pnl": transaction.get("pl")}
        record["state"] = "CLOSED"
        record["close_transaction_ids"] = response.get("relatedTransactionIDs", [])
        self._persist()
        return self.reconcile(run_id)

    def _position(self, instrument: str) -> dict[str, Any]:
        try:
            return self._request(f"/accounts/{self.client.account_id}/positions/{instrument}").get("position", {})
        except OandaBrokerError as exc:
            if exc.status == 404:
                return {}
            raise

    def _open_trades(self, instrument: str) -> list[dict[str, Any]]:
        return [item for item in self._request(f"/accounts/{self.client.account_id}/openTrades").get("trades", [])
                if item.get("instrument") == instrument]

    def reconcile(self, run_id: str) -> dict[str, Any]:
        record = self.data["validations"].get(run_id)
        if not record:
            raise OandaBrokerError("validation_not_found", "validation run not found")
        order = None
        if record.get("order_id"):
            try:
                order = self._request(f"/accounts/{self.client.account_id}/orders/{record['order_id']}").get("order")
            except OandaBrokerError as exc:
                if exc.status != 404:
                    raise
        trade = None
        if record.get("trade_id"):
            try:
                trade = self._request(f"/accounts/{self.client.account_id}/trades/{record['trade_id']}").get("trade")
            except OandaBrokerError as exc:
                if exc.status != 404:
                    raise
        position = self._position(record["instrument"])
        open_trades = self._open_trades(record["instrument"])
        pending = [item for item in self.client.pending_orders() if item.get("instrument") == record["instrument"]]
        result = {"state": record.get("state"), "order": _redact(order), "trade": _redact(trade),
                  "position": _redact(position), "open_trades": _redact(open_trades),
                  "pending_orders": _redact(pending), "record": _redact(record)}
        self._persist()
        return result

    def validation_state(self, run_id: str) -> dict[str, Any]:
        return _redact(self.data["validations"].get(run_id, {}))
