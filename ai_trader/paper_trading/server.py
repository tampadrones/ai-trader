"""Minimal read-only operational status server for the paper runtime."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
import signal
import threading
import time
import os

from .engine import PaperTradingEngine
from .alpaca_broker import AlpacaBrokerError, AlpacaBrokerSafetyError, AlpacaPaperBroker
from .market_runtime import AlpacaMarketRuntime
from .risk import RiskConfig
from .strategies import LiveDataValidationStrategy
from .execution_config import resolve_execution_config
from .operator_dashboard import build_operator_snapshot, dashboard_html, _research_snapshot
from .fx_runtime import OandaFxRuntime
from .fx_dual import FxDualPaperRuntime
from .storage import PersistentStoragePreflight, StorageRuntimeGuard


def _serve_storage_fault(host: str, port: int, report: dict[str, object]) -> None:
    """Read-only degraded endpoint; never constructs brokers or databases."""
    payload = json.dumps({"status": "STORAGE_UNAVAILABLE", "execution": "HALTED",
                          "storage": report}, sort_keys=True).encode()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/health":
                body, code = payload, 503
            elif self.path in {"/status", "/operator", "/api/operator/overview"}:
                body, code = payload, 503
            else:
                self.send_error(404)
                return
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *_args):
            return
    ThreadingHTTPServer((host, port), Handler).serve_forever()


def serve(state_path: str, host: str, port: int, mode: str, market_data: str = "alpaca") -> None:
    storage_root = os.getenv("AI_TRADER_STORAGE_ROOT", "/mnt/storage")
    storage_preflight = PersistentStoragePreflight(storage_root)
    storage_report = storage_preflight.check()
    if mode == "PAPER" and not storage_report.operational_ready:
        print(json.dumps({"event": "storage_preflight_failed", **storage_report.as_dict()}, sort_keys=True), flush=True)
        _serve_storage_fault(host, port, storage_report.as_dict())
        return
    storage_guard = StorageRuntimeGuard(storage_preflight, storage_report) if mode == "PAPER" else None
    validation_strategy = None
    retire_validation = os.getenv("RETIRE_VALIDATION_STRATEGIES", "false").lower() == "true"
    if mode == "PAPER" and market_data == "alpaca":
        validation_strategy = LiveDataValidationStrategy("SPY", 5, 20, 0.01)
        risk_config = RiskConfig(
            max_position_notional=2_000.0,
            max_position_percent_equity=0.02,
            max_gross_exposure=5_000.0,
            max_net_exposure=2_000.0,
            max_order_notional=2_000.0,
            max_open_orders=1,
            max_daily_loss=250.0,
            max_drawdown=500.0,
            max_trades_per_day=4,
            allow_shorting=False,
            symbol_allowlist={"SPY"},
            strategy_allowlist={validation_strategy.strategy_id},
            market_hours_only=True,
            stale_data_limit_seconds=300,
        )
    else:
        risk_config = None
    execution_config = resolve_execution_config()
    execution_mode = execution_config.mode
    print(json.dumps({"event": "startup", **execution_config.status()}, sort_keys=True), flush=True)
    external_switch = (
        execution_mode == "DUAL_PAPER"
        and os.getenv("ALPACA_PAPER_EXECUTION_ENABLED", "false").lower() == "true"
        and os.getenv("ALPACA_PAPER_DRY_RUN", "true").lower() != "true"
    )
    brokerage = None
    brokerage_status = {
        "provider": "alpaca",
        "environment": "PAPER",
        "endpoint_verified": False,
        "authenticated": False,
        "account_status": "UNKNOWN",
        "execution_enabled": external_switch,
    }
    try:
        brokerage = AlpacaPaperBroker()
        preflight = brokerage.read_only_preflight()
        brokerage_status.update({
            "endpoint_verified": True,
            "authenticated": True,
            "account_status": preflight.get("account_status", "UNKNOWN"),
            "trading_blocked": preflight.get("trading_blocked"),
            "execution_enabled": external_switch,
        })
    except (AlpacaBrokerSafetyError, AlpacaBrokerError):
        brokerage = None
    engine = PaperTradingEngine(
        state_path, mode=mode, risk_config=risk_config,
        execution_mode=execution_mode, alpaca_broker=brokerage, storage_guard=storage_guard)
    if storage_report.operational_ready:
        engine.store.save_event("storage-preflight-passed", "storage_transition",
                                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                {"status": "STORAGE_PREFLIGHT_PASSED", "root": storage_report.root})
        engine.store.conn.commit()
    market_runtime = (AlpacaMarketRuntime(
        engine.store, engine=engine, strategy=(None if retire_validation else validation_strategy))
        if mode == "PAPER" and market_data == "alpaca" else None)
    fx_mode = os.getenv("FX_EXECUTION_MODE", "DISABLED").strip().upper()
    if fx_mode not in {"DISABLED", "INTERNAL_PAPER", "FX_DUAL_PAPER"}:
        print(json.dumps({"event": "fx_startup_rejected", "reason": "FX_EXECUTION_MODE_INVALID"}), flush=True)
        fx_mode = "DISABLED"
    try:
        fx_runtime = (FxDualPaperRuntime.from_environment(engine.store, enabled=True)
                      if fx_mode == "FX_DUAL_PAPER" else OandaFxRuntime.from_environment())
    except Exception as exc:
        print(json.dumps({"event": "fx_startup_degraded", "reason": type(exc).__name__}), flush=True)
        fx_runtime = OandaFxRuntime.from_environment()
    started_at = time.time()
    httpd: ThreadingHTTPServer | None = None
    stopping = threading.Event()

    if retire_validation:
        lifecycle = engine.store.get_state("strategy_lifecycle") or {}
        lifecycle.update({"live_data_validation": "VALIDATION_COMPLETE", "live_data_validation_fx": "VALIDATION_COMPLETE"})
        engine.store.set_state("strategy_lifecycle", lifecycle)
        engine.store.conn.commit()
    if market_runtime:
        market_runtime.start()
    fx_runtime.start()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path in ("/", "/operator"):
                body = dashboard_html()
                content_type = "text/html; charset=utf-8"
            elif self.path.startswith("/api/operator/"):
                resource = self.path.removeprefix("/api/operator/").rstrip("/")
                allowed = {"overview", "strategies", "positions", "orders", "pnl", "risk", "market-data", "audit", "forex", "portfolio", "research/strategies", "research/runs"}
                if resource not in allowed and not resource.startswith("research/runs/"):
                    self.send_error(404)
                    return
                snapshot = build_operator_snapshot(engine, market_runtime, brokerage_status, fx_runtime)
                if resource == "overview": payload = snapshot
                elif resource in {"research/strategies", "research/runs"}: payload = _research_snapshot()[resource.rsplit("/", 1)[1]]
                elif resource.startswith("research/runs/"):
                    run_id = resource.removeprefix("research/runs/")
                    payload = next((item for item in _research_snapshot()["runs"] if item["run_id"] == run_id), None)
                    if payload is None: self.send_error(404); return
                else: payload = snapshot[resource.replace("-", "_")]
                body = json.dumps(payload, sort_keys=True).encode()
                content_type = "application/json"
            elif self.path not in ("/health", "/status", "/metrics"):
                self.send_error(404)
                return
            elif self.path == "/metrics":
                snapshot = engine.status()
                lines = [market_runtime.metrics() if market_runtime else "ai_trader_engine_up 1\n"]
                lines.extend([
                    f"ai_trader_strategy_evaluations {snapshot['audit_counts']['strategy_decisions']}",
                    f"ai_trader_risk_decisions {snapshot['audit_counts']['risk_decisions']}",
                    f"ai_trader_paper_orders {snapshot['audit_counts']['orders']}",
                    f"ai_trader_paper_fills {snapshot['audit_counts']['fills']}",
                    f"ai_trader_equity {snapshot['account']['equity']}",
                ])
                dual_metrics = snapshot["dual"]["metrics"]
                for metric in (
                    "logical_orders", "internal_orders", "alpaca_orders", "internal_fills",
                    "alpaca_fills", "reconciliation_matches", "reconciliation_mismatches",
                    "external_safe_halts", "duplicate_prevention_events",
                    "external_submission_unknown",
                ):
                    lines.append(f"ai_trader_dual_{metric} {dual_metrics[metric]}")
                body = "\n".join(lines).encode()
                content_type = "text/plain; version=0.0.4"
            else:
                body_data = engine.status()
                body_data["lifecycle"] = market_runtime.lifecycle if market_runtime else "RUNNING"
                body_data["uptime_seconds"] = round(time.time() - started_at, 3)
                retired = (engine.store.get_state("strategy_lifecycle") or {}).get("live_data_validation") in {"VALIDATION_COMPLETE", "SUSPENDED", "RETIRED"}
                body_data["trading_enabled"] = bool(
                    market_runtime and market_runtime.strategy and not body_data["kill_switch"] and not retired
                )
                body_data["safe_halt"] = engine.dual.safe_halt
                body_data["market_data_provider"] = "alpaca" if market_runtime else None
                body_data["market_data_feed"] = market_runtime.feed if market_runtime else None
                body_data["execution_provider"] = "internal_paper+alpaca_paper" if engine.dual.enabled else "internal_paper"
                body_data["execution_config"] = {
                    **execution_config.status(),
                    "alpaca_paper": {"enabled": bool(engine.dual.enabled)},
                }
                body_data["external_broker_orders_enabled"] = bool(engine.dual.enabled)
                body_data["brokerage"] = dict(brokerage_status)
                body_data["strategy"] = (market_runtime.strategy.status() if market_runtime and market_runtime.strategy else {
                    "enabled": [], "smoke_strategy": "TEST_ONLY_DISABLED",
                    "last_evaluation": engine.last_strategy_evaluation,
                })
                body_data["provider"] = market_runtime.status() if market_runtime else {"provider": None, "connected": False}
                body_data["forex"] = fx_runtime.status()
                dual_status = body_data["dual"]
                dual_status["internal"].update({
                    "enabled": True,
                    "position": body_data["positions"].get("SPY", {"quantity": 0.0}),
                    "open_orders": body_data["open_orders"],
                })
                dual_status["alpaca_paper"].update({
                    "endpoint_verified": brokerage_status["endpoint_verified"],
                    "authenticated": brokerage_status["authenticated"],
                    "position": {"symbol": "SPY", "quantity": engine.dual.strategy_owned_quantity},
                    "open_orders": sum(1 for item in engine.dual.external_orders.values()
                                       if item.get("status") not in {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}),
                    "safe_halt": engine.dual.safe_halt,
                })
                body = json.dumps(body_data, sort_keys=True).encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            if self.path != "/control/kill-switch":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload.get("active"), bool):
                    raise ValueError("active must be boolean")
                engine.set_kill_switch(payload["active"])
                body = json.dumps({"kill_switch": payload["active"]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                self.send_error(400, str(exc))

        def log_message(self, *_args):
            return

    httpd = ThreadingHTTPServer((host, port), Handler)

    def shutdown(_signum, _frame):
        if stopping.is_set():
            return
        stopping.set()
        if market_runtime:
            market_runtime.stop()
        fx_runtime.stop()
        engine.close()
        if httpd:
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        httpd.serve_forever()
    finally:
        if market_runtime:
            market_runtime.stop()
        fx_runtime.stop()
        engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="state/paper_trader/paper.db")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--mode", choices=["PAPER", "REPLAY"], default="PAPER")
    parser.add_argument("--market-data", choices=["alpaca", "none"], default="alpaca")
    args = parser.parse_args()
    serve(args.state, args.host, args.port, args.mode, args.market_data)
