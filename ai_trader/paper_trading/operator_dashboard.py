"""Read-only operator projections for the PAPER runtime."""

from __future__ import annotations

from dataclasses import asdict
import json
from typing import Any

from .session_calendar import market_is_open


def _research_snapshot() -> dict[str, Any]:
    """Read-only research projection; unavailable research is an empty view."""
    try:
        import os
        from ai_trader.research.pipeline import ResearchStore, StrategyRegistry
        db = os.getenv("RESEARCH_DB_PATH", "state/paper_trader/research.db")
        registry = StrategyRegistry(os.getenv("RESEARCH_REGISTRY_PATH", db))
        store = ResearchStore(db)
        return {"strategies": registry.definitions(), "runs": store.runs(), "execution_eligibility": "SHADOW_ONLY", "live": "DISABLED"}
    except Exception:
        return {"strategies": [], "runs": [], "execution_eligibility": "SHADOW_ONLY", "live": "DISABLED"}


def _safe_execution(record: dict[str, Any]) -> dict[str, Any]:
    def pick(value: dict[str, Any], *keys: str) -> dict[str, Any]:
        return {key: value.get(key) for key in keys if key in value}

    return {
        "correlation_id": record.get("correlation_id"), "strategy": record.get("strategy"),
        "symbol": record.get("symbol"), "side": record.get("side"),
        "requested_quantity": record.get("requested_quantity"),
        "bar_timestamp": record.get("bar_timestamp"), "risk_approved": record.get("risk_approved"),
        "risk_reason": record.get("risk_reason"), "status": record.get("status"),
        "internal": pick(record.get("internal", {}), "order_id", "status", "filled_quantity",
                           "average_fill_price", "submitted_at", "fill_time"),
        "alpaca": pick(record.get("alpaca", {}), "status", "raw_status", "filled_quantity",
                         "average_fill_price", "submitted_at", "accepted_at", "fill_time"),
        "comparison": pick(record.get("comparison", {}), "quantity_difference", "fill_price_difference",
                             "fill_price_difference_bps", "fill_time_difference_ms", "terminal_state_match",
                             "position_reconciled"),
    }


def _audit_events(engine, limit: int = 200) -> list[dict[str, Any]]:
    rows = engine.store.conn.execute(
        "SELECT event_id,event_type,timestamp,payload FROM audit ORDER BY timestamp DESC LIMIT ?", (limit,)
    ).fetchall()
    result = []
    for row in reversed(rows):
        payload = json.loads(row["payload"])
        if row["event_type"] in {"order", "fill", "order_status"}:
            payload = {key: payload.get(key) for key in (
                "order_id", "fill_id", "symbol", "side", "quantity", "price", "status",
                "filled_quantity", "execution_correlation_id", "from", "to", "source",
            ) if key in payload}
        result.append({"event_id": row["event_id"], "event_type": row["event_type"],
                       "timestamp": row["timestamp"], "payload": payload})
    return result


def build_operator_snapshot(engine, market_runtime=None, brokerage_status: dict[str, Any] | None = None,
                            fx_runtime=None) -> dict[str, Any]:
    status = engine.status()
    strategy_status = market_runtime.strategy.status() if market_runtime and market_runtime.strategy else {}
    pnl = status["strategy_pnl"]
    strategy_id = strategy_status.get("strategy_id", "live_data_validation")
    strategy_pnl = pnl.get("strategies", {}).get(strategy_id, {})
    market = market_runtime.status() if market_runtime else {"provider": None, "connected": False, "symbols": {}}
    risk_config = asdict(engine.risk.config)
    # RiskConfig contains sets for allow-lists; operator API responses must be
    # JSON-safe and must not expose any runtime-only objects.
    for key in ("symbol_allowlist", "strategy_allowlist"):
        if isinstance(risk_config.get(key), set):
            risk_config[key] = sorted(risk_config[key])
    fx_status = fx_runtime.status() if fx_runtime else {
        "asset_class": "FOREX", "provider": "OANDA", "environment": "PRACTICE",
        "read_only": True, "external_execution_enabled": False, "lifecycle": "NOT_STARTED",
        "connected": False, "authenticated": False, "account_selected": False,
        "quotes": {}, "instruments": {},
    }
    fx_executor = fx_status.get("executor", {})
    fx_strategy = fx_status.get("strategy", {})
    fx_records = fx_executor.get("records", [])
    lifecycle = engine.store.get_state("strategy_lifecycle") or {}
    portfolio = engine.portfolio.summarize(status, fx_status)
    fx_pnl = pnl.get("asset_class_pnl", {}).get("FOREX", {
        "realized_pnl": 0.0, "unrealized_pnl": 0.0, "total_pnl": 0.0, "trade_count": 0,
    })
    return {
        "overview": {
            "title": "PAPER TRADING", "live": "DISABLED", "execution_mode": status["execution_mode"],
            "forex_execution_mode": fx_status.get("execution_mode", "DISABLED"),
            "execution_config": status["execution_config"], "market": "OPEN" if market_is_open() else "CLOSED",
            "market_data": {"provider": market.get("provider"), "feed": market.get("feed"),
                            "connected": market.get("connected"), "lifecycle": market.get("lifecycle")},
            "brokerage": brokerage_status or {}, "account": status["account"],
            "positions": status["positions"], "open_orders": status["open_orders"],
            "pnl": strategy_pnl, "database_health": status["database_health"],
            "asset_classes": {"EQUITIES": {"status": "ACTIVE"},
                              "FOREX": {"status": fx_status["lifecycle"],
                                         "execution_mode": fx_status.get("execution_mode"),
                                         "halt": fx_status.get("halt", False)}},
            "portfolio": {"reference_equity": portfolio["reference_equity"],
                          "total_pnl": portfolio["total_pnl"],
                          "gross_exposure": portfolio["gross_exposure"],
                          "net_exposure": portfolio["net_exposure"],
                          "global_halt": portfolio["global_halt"]},
            "storage": status.get("storage", {"status": "NOT_CONFIGURED", "halt_active": False}),
        },
        "strategies": [{**strategy_status, "pnl": strategy_pnl,
                         "lifecycle": lifecycle.get(strategy_status.get("strategy_id", "live_data_validation"), "RUNNING"),
                         "classification": strategy_status.get("classification", "VALIDATION_ONLY")},
                       {**fx_strategy, "pnl": fx_pnl, "asset_class": "FOREX",
                        "lifecycle": lifecycle.get("live_data_validation_fx", fx_status.get("lifecycle", "RUNNING"))}],
        "positions": {
            "logical_strategy": {"symbol": "SPY", "quantity": status["dual"]["alpaca_paper"].get("position", {}).get("quantity", 0.0)},
            "internal_paper": status["dual"]["internal"],
            "alpaca_paper": status["dual"]["alpaca_paper"],
            "reconciliation": status["dual"]["reconciliation"],
            "forex": {"strategy_position_units": fx_executor.get("strategy_position_units", 0.0),
                       "internal_position_units": fx_executor.get("internal", {}).get("positions", {}).get("EUR_USD", {}).get("quantity", 0.0),
                       "oanda_position_units": fx_executor.get("oanda", {}).get("position_units", 0.0),
                       "reconciliation": fx_executor.get("reconciliation", {})},
        },
        "orders": ([_safe_execution(record) for record in engine.dual.reconciliations.values()]
                   + [{"asset_class": "FOREX", "execution_mode": "FX_DUAL_PAPER", **record}
                      for record in fx_records]),
        "pnl": pnl,
        "risk": {
            "configured": risk_config, "trades_today": engine.risk.trades_today,
            "session_date": engine.risk_session_date, "kill_switch": status["kill_switch"],
            "safe_halt": engine.dual.safe_halt, "fx_safe_halt": fx_status.get("halt", False),
            "stale_data_gate": True,
            "market_hours_gate": engine.risk.config.market_hours_only,
            "recent_rejections": [event for event in _audit_events(engine, 100)
                                   if event["event_type"] == "risk_decision" and not event["payload"].get("approved")][-20:],
        },
        "market_data": market,
        "audit": _audit_events(engine),
        "forex": {"provider": "OANDA", "environment": "PRACTICE",
                   "external_execution_enabled": False, "market_data": fx_status,
                   "execution_mode": fx_status.get("execution_mode", "DISABLED"),
                   "strategy": fx_strategy, "pnl": fx_pnl,
                   "reconciliation": fx_executor.get("reconciliation", {}),
                   "halt": fx_status.get("halt", False)},
        "portfolio": portfolio,
        "storage": status.get("storage", {"status": "NOT_CONFIGURED", "halt_active": False}),
    }


def dashboard_html() -> bytes:
    return '''<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Trader Operator</title><style>body{font:14px system-ui;background:#0b1220;color:#e5e7eb;margin:0}main{max-width:1200px;margin:auto;padding:24px}section{background:#111827;border:1px solid #263244;border-radius:10px;padding:16px;margin:12px 0}pre{white-space:pre-wrap;overflow:auto;color:#cbd5e1}.safe{color:#86efac}button{background:#1f2937;color:#e5e7eb;border:1px solid #475569;padding:8px;border-radius:6px}</style></head>
<body><main><h1>PAPER TRADING</h1><p><span class="safe">LIVE: DISABLED</span> · Read-only operator dashboard <button id="refresh">Refresh</button> <span id="updated"></span></p>
<section id="overview"></section><section><h2>Total Portfolio</h2><pre id="portfolio"></pre></section><section><h2>Strategies</h2><pre id="strategies"></pre></section><section><h2>Research (read-only, SHADOW only)</h2><pre id="research"></pre></section><section><h2>Positions</h2><pre id="positions"></pre></section><section><h2>Orders / Fills</h2><pre id="orders"></pre></section><section><h2>P&amp;L</h2><pre id="pnl"></pre></section><section><h2>Risk</h2><pre id="risk"></pre></section><section><h2>Market Data</h2><pre id="market_data"></pre></section><section><h2>FOREX · OANDA PRACTICE · EXTERNAL FX EXECUTION DISABLED</h2><pre id="forex"></pre></section><section><h2>Audit</h2><pre id="audit"></pre></section></main>
<script>const pretty=x=>JSON.stringify(x,null,2);async function load(){const r=await fetch('/api/operator/overview');const d=await r.json();const q=await fetch('/api/operator/research/runs');const research=await q.json();const o=d.overview;document.querySelector('#overview').innerHTML='<b>Mode:</b> '+o.execution_mode+' · <b>Market:</b> '+o.market+' · <b>Data:</b> '+(o.market_data.provider||'—')+' / '+(o.market_data.feed||'—')+' · <b>Equity:</b> '+o.account.equity+' · <b>Tracked P&amp;L:</b> '+(o.pnl.total_pnl||0);for(const k of ['portfolio','strategies','positions','orders','pnl','risk','market_data','forex','audit'])document.querySelector('#'+k).textContent=pretty(d[k]);document.querySelector('#research').textContent=pretty(research);document.querySelector('#updated').textContent=new Date().toLocaleTimeString()}document.querySelector('#refresh').onclick=load;load();setInterval(load,10000);</script></body></html>'''.encode()
