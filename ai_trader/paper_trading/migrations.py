"""Transactional, repeatable repairs for paper-runtime persistence defects."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


MIGRATION_ID = "paper-persistence-v1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _feed(event_id: str, payload: dict[str, Any]) -> str:
    return str(payload.get("feed") or (event_id.split(":")[2] if ":" in event_id else "unknown")).lower()


def _canonical_key(row: sqlite3.Row, payload: dict[str, Any]) -> str:
    provider = str(payload.get("provider") or "unknown").lower()
    interval = str(payload.get("interval") or "1m").lower()
    return f"{provider}|{row['symbol']}|{interval}|{row['timestamp']}"


def _bar_values(payload: dict[str, Any]) -> tuple[Any, ...]:
    bar = payload.get("bar", payload)
    return tuple(bar.get(name) for name in ("open", "high", "low", "close", "volume"))


def _same_values(left: tuple[Any, ...], right: tuple[Any, ...]) -> bool:
    for a, b in zip(left, right):
        try:
            if not math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-12):
                return False
        except (TypeError, ValueError):
            if a != b:
                return False
    return True


def _ensure_schema(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(market_bars)")}
    if "canonical_key" not in columns:
        conn.execute("ALTER TABLE market_bars ADD COLUMN canonical_key TEXT")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_migrations (
            migration_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL, details TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS market_bar_migrations (
            migration_id TEXT NOT NULL, canonical_key TEXT NOT NULL,
            kept_event_id TEXT NOT NULL, removed_event_ids TEXT NOT NULL,
            details TEXT NOT NULL, migrated_at TEXT NOT NULL,
            PRIMARY KEY (migration_id, canonical_key)
        )
    """)


def _repair_bars(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT * FROM market_bars ORDER BY timestamp,event_id").fetchall()
    groups: dict[str, list[tuple[sqlite3.Row, dict[str, Any]]]] = {}
    for row in rows:
        payload = json.loads(row["payload"])
        key = _canonical_key(row, payload)
        conn.execute("UPDATE market_bars SET canonical_key=? WHERE event_id=?", (key, row["event_id"]))
        groups.setdefault(key, []).append((row, payload))

    duplicate_groups = 0
    duplicate_rows = 0
    conflicts = 0
    for key, items in groups.items():
        if len(items) < 2:
            continue
        duplicate_groups += 1
        baseline = _bar_values(items[0][1])
        if any(not _same_values(baseline, _bar_values(item[1])) for item in items[1:]):
            conflicts += 1
            continue
        ranked = sorted(items, key=lambda item: (int(_feed(item[0]["event_id"], item[1]) == "iex"), item[0]["received_at"], item[0]["event_id"]), reverse=True)
        kept_row, kept_payload = ranked[0]
        removed = [item[0]["event_id"] for item in ranked[1:]]
        provenance = []
        for item_row, item_payload in ranked:
            provenance.append({
                "event_id": item_row["event_id"],
                "feed": _feed(item_row["event_id"], item_payload),
                "received_at": item_row["received_at"],
            })
        kept_payload["feed"] = _feed(kept_row["event_id"], kept_payload)
        kept_payload["provenance_history"] = provenance
        conn.execute("UPDATE market_bars SET payload=? WHERE event_id=?", (json.dumps(kept_payload, sort_keys=True), kept_row["event_id"]))
        conn.executemany("DELETE FROM market_bars WHERE event_id=?", ((event_id,) for event_id in removed))
        conn.execute(
            "INSERT INTO market_bar_migrations VALUES (?,?,?,?,?,?)",
            (MIGRATION_ID, key, kept_row["event_id"], json.dumps(removed), json.dumps({"reason": "identical logical bar; feed relabel consolidation"}), _now()),
        )
        duplicate_rows += len(removed)
    if conflicts:
        raise ValueError(f"conflicting canonical market bars: {conflicts}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_market_bars_canonical_key ON market_bars(canonical_key)")
    return {"duplicate_groups": duplicate_groups, "rows_removed": duplicate_rows, "conflicts": conflicts}


def _repair_orders(conn: sqlite3.Connection) -> dict[str, int]:
    orders = []
    for row in conn.execute("SELECT event_id,payload FROM audit WHERE event_type='order'"):
        orders.append((row["event_id"], json.loads(row["payload"])))
    fills: dict[str, float] = {}
    for row in conn.execute("SELECT payload FROM audit WHERE event_type='fill'"):
        fill = json.loads(row["payload"])
        fills[fill["order_id"]] = fills.get(fill["order_id"], 0.0) + float(fill["quantity"])
    changed = 0
    for event_id, order in orders:
        order_id = order.get("order_id")
        intent = order.get("intent", {})
        quantity = float(intent.get("quantity", 0.0))
        filled = fills.get(order_id, 0.0)
        if filled > quantity + 1e-12:
            raise ValueError(f"fill quantity exceeds order quantity: {order_id}")
        if quantity > 0 and math.isclose(filled, quantity, rel_tol=0.0, abs_tol=1e-12) and order.get("status") != "FILLED":
            before = order.get("status")
            order["status"] = "FILLED"
            order["filled_quantity"] = filled
            order["lifecycle_history"] = [{"status": before, "source": "historical_order_audit"}, {"status": "FILLED", "source": "fill_reconciliation"}]
            conn.execute("UPDATE audit SET payload=? WHERE event_id=?", (json.dumps(order, sort_keys=True), event_id))
            status_event_id = f"{order_id}:status:FILLED"
            conn.execute(
                "INSERT OR IGNORE INTO audit VALUES (?,?,?,?)",
                (status_event_id, "order_status", order.get("created_at", _now()), json.dumps({"order_id": order_id, "from": before, "to": "FILLED", "source": "fill_reconciliation"}, sort_keys=True)),
            )
            changed += 1
    return {"orders_changed": changed}


def repair_database(path: str | Path) -> dict[str, Any]:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        _ensure_schema(conn)
        existing = conn.execute("SELECT details FROM paper_migrations WHERE migration_id=?", (MIGRATION_ID,)).fetchone()
        if existing:
            return {"migration_id": MIGRATION_ID, "already_applied": True, **json.loads(existing[0])}
        bars = _repair_bars(conn)
        orders = _repair_orders(conn)
        details = {**bars, **orders}
        conn.execute("INSERT INTO paper_migrations VALUES (?,?,?)", (MIGRATION_ID, _now(), json.dumps(details, sort_keys=True)))
        conn.commit()
        return {"migration_id": MIGRATION_ID, "already_applied": False, **details}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
