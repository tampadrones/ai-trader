"""Small transactional SQLite event/state store for the paper runtime."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from .domain import json_default


class PaperStore:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # The read-only status server uses a threaded HTTP server.  SQLite
        # access remains serialized by the engine's event loop, but the
        # connection must be usable by the status thread as well.
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS processed (event_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit (event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
                                          timestamp TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS market_bars (event_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
                                                timestamp TEXT NOT NULL, payload TEXT NOT NULL,
                                                received_at TEXT NOT NULL, canonical_key TEXT);
        CREATE TABLE IF NOT EXISTS paper_migrations (
            migration_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL, details TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS market_bar_migrations (
            migration_id TEXT NOT NULL, canonical_key TEXT NOT NULL,
            kept_event_id TEXT NOT NULL, removed_event_ids TEXT NOT NULL,
            details TEXT NOT NULL, migrated_at TEXT NOT NULL,
            PRIMARY KEY (migration_id, canonical_key)
        );
        """)
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(market_bars)")}
        if "canonical_key" not in columns:
            self.conn.execute("ALTER TABLE market_bars ADD COLUMN canonical_key TEXT")
        self.conn.commit()

    def get_state(self, key: str) -> Any | None:
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set_state(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO state(key,value) VALUES (?,?)", (key, json.dumps(value, default=json_default)))

    def is_processed(self, event_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM processed WHERE event_id=?", (event_id,)).fetchone() is not None

    def save_event(self, event_id: str, event_type: str, timestamp: str, payload: Any) -> None:
        self.conn.execute("INSERT OR IGNORE INTO audit VALUES (?,?,?,?)", (event_id, event_type, timestamp, json.dumps(payload, sort_keys=True, default=str)))

    def mark_processed(self, event_id: str, timestamp: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO processed VALUES (?,?)", (event_id, timestamp))

    def count_events(self, event_type: str | None = None) -> int:
        if event_type is None:
            row = self.conn.execute("SELECT COUNT(*) FROM audit").fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) FROM audit WHERE event_type=?", (event_type,)).fetchone()
        return int(row[0])

    def integrity_check(self) -> str:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0])

    def save_market_bar(self, event_id: str, symbol: str, timestamp: str, payload: Any, received_at: str) -> bool:
        # Older paper-runtime caches used the replay event ID.  Treat that
        # legacy form as the same natural bar identity during migration.
        legacy_id = f"bar:{symbol}:{timestamp}"
        if event_id != legacy_id and self.conn.execute("SELECT 1 FROM market_bars WHERE event_id=?", (legacy_id,)).fetchone():
            return False
        encoded = json.dumps(payload, sort_keys=True, default=json_default)
        bar = payload.get("bar", payload) if isinstance(payload, dict) else {}
        provider = str(payload.get("provider", "unknown")).lower() if isinstance(payload, dict) else "unknown"
        interval = str(payload.get("interval", "1m")).lower() if isinstance(payload, dict) else "1m"
        canonical_key = f"{provider}|{symbol}|{interval}|{timestamp}"
        existing = self.conn.execute(
            "SELECT event_id,payload FROM market_bars WHERE canonical_key=?", (canonical_key,)
        ).fetchone()
        if existing is not None:
            existing_payload = json.loads(existing["payload"])
            existing_bar = existing_payload.get("bar", existing_payload)
            fields = ("open", "high", "low", "close", "volume")
            for field in fields:
                try:
                    same = math.isclose(float(existing_bar.get(field)), float(bar.get(field)), rel_tol=0.0, abs_tol=1e-12)
                except (TypeError, ValueError):
                    same = existing_bar.get(field) == bar.get(field)
                if not same:
                    raise ValueError(f"conflicting canonical market bar: {canonical_key}")
            self.conn.commit()
            return False
        cursor = self.conn.execute(
            "INSERT INTO market_bars(event_id,symbol,timestamp,payload,received_at,canonical_key) VALUES (?,?,?,?,?,?)",
            (event_id, symbol, timestamp, encoded, received_at, canonical_key),
        )
        self.conn.commit()
        return cursor.rowcount == 1

    def count_market_bars(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM market_bars").fetchone()
        return int(row[0])

    def latest_market_bar(self, symbol: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "SELECT timestamp, received_at FROM market_bars WHERE symbol=? ORDER BY timestamp DESC LIMIT 1",
            (symbol,),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def count_market_bars_symbol(self, symbol: str) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM market_bars WHERE symbol=?", (symbol,)).fetchone()
        return int(row[0])

    def update_order_audit_status(self, order_id: str, status: str, filled_quantity: float, timestamp: str) -> None:
        rows = self.conn.execute("SELECT event_id,payload FROM audit WHERE event_type='order'").fetchall()
        for row in rows:
            payload = json.loads(row["payload"])
            if payload.get("order_id") != order_id:
                continue
            previous = payload.get("status")
            payload["status"] = status
            payload["filled_quantity"] = filled_quantity
            history = payload.setdefault("lifecycle_history", [])
            if not history or history[-1].get("status") != status:
                history.append({"status": status, "timestamp": timestamp, "source": "paper_fill"})
            self.conn.execute("UPDATE audit SET payload=? WHERE event_id=?", (json.dumps(payload, sort_keys=True), row["event_id"]))
            status_event_id = f"{order_id}:status:{status}:{timestamp}"
            self.save_event(status_event_id, "order_status", timestamp, {
                "order_id": order_id, "from": previous, "to": status, "source": "paper_fill",
            })
            return

    def recent_market_bars(self, symbol: str, limit: int = 100) -> list[Any]:
        rows = self.conn.execute(
            "SELECT payload FROM market_bars WHERE symbol=? ORDER BY timestamp DESC LIMIT ?",
            (symbol, limit),
        ).fetchall()
        result = []
        for row in reversed(rows):
            item = json.loads(row[0])["bar"]
            item["timestamp"] = datetime.fromisoformat(item["timestamp"])
            from .domain import MarketBar
            result.append(MarketBar(**item))
        return result

    def all_market_bars(self, symbol: str) -> list[Any]:
        """Return the authoritative canonical bars for a symbol in time order."""
        rows = self.conn.execute(
            "SELECT payload FROM market_bars WHERE symbol=? ORDER BY timestamp ASC",
            (symbol,),
        ).fetchall()
        result = []
        from .domain import MarketBar
        for row in rows:
            item = json.loads(row[0])["bar"]
            item["timestamp"] = datetime.fromisoformat(item["timestamp"])
            result.append(MarketBar(**item))
        return result

    def transaction(self):
        return self.conn

    def close(self) -> None:
        self.conn.close()
