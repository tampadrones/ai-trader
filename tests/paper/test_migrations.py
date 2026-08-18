import json
import sqlite3
from datetime import datetime, timezone

from ai_trader.paper_trading.migrations import repair_database
from ai_trader.paper_trading.persistence import PaperStore


def make_db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE processed (event_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL);
    CREATE TABLE audit (event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE market_bars (event_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL, received_at TEXT NOT NULL);
    """)
    return conn


def bar_payload(feed, close=100):
    return json.dumps({"bar": {"symbol": "SPY", "timestamp": "2026-08-17T13:30:00+00:00", "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 10}, "provider": "alpaca", "feed": feed, "interval": "1m"})


def test_migration_merges_relabelled_identical_bars_and_is_idempotent(tmp_path):
    path = tmp_path / "repair.db"
    conn = make_db(path)
    conn.execute("INSERT INTO market_bars VALUES (?,?,?,?,?)", ("bar:alpaca:sip:SPY:1m:2026-08-17T13:30:00+00:00", "SPY", "2026-08-17T13:30:00+00:00", bar_payload("sip"), "2026-08-17T13:31:00+00:00"))
    conn.execute("INSERT INTO market_bars VALUES (?,?,?,?,?)", ("bar:alpaca:iex:SPY:1m:2026-08-17T13:30:00+00:00", "SPY", "2026-08-17T13:30:00+00:00", bar_payload("iex"), "2026-08-17T13:32:00+00:00"))
    conn.commit(); conn.close()
    result = repair_database(path)
    assert result["rows_removed"] == 1
    result2 = repair_database(path)
    assert result2["already_applied"] is True
    conn = sqlite3.connect(path)
    assert conn.execute("select count(*) from market_bars").fetchone()[0] == 1
    assert conn.execute("select value from json_each((select payload from market_bars)) where key='feed'").fetchone()[0] == "iex"
    conn.close()


def test_migration_rejects_conflicting_bar_values(tmp_path):
    path = tmp_path / "conflict.db"
    conn = make_db(path)
    conn.execute("INSERT INTO market_bars VALUES (?,?,?,?,?)", ("bar:alpaca:sip:SPY:1m:2026-08-17T13:30:00+00:00", "SPY", "2026-08-17T13:30:00+00:00", bar_payload("sip", 100), "2026-08-17T13:31:00+00:00"))
    conn.execute("INSERT INTO market_bars VALUES (?,?,?,?,?)", ("bar:alpaca:iex:SPY:1m:2026-08-17T13:30:00+00:00", "SPY", "2026-08-17T13:30:00+00:00", bar_payload("iex", 101), "2026-08-17T13:32:00+00:00"))
    conn.commit(); conn.close()
    try:
        repair_database(path)
    except ValueError as exc:
        assert "conflicting" in str(exc)
    else:
        raise AssertionError("conflicting bars were silently merged")


def test_migration_reconciles_filled_order_without_changing_fill(tmp_path):
    path = tmp_path / "orders.db"
    conn = make_db(path)
    order = {"order_id": "order-1", "status": "ACCEPTED", "filled_quantity": 0, "intent": {"quantity": 2, "symbol": "SPY"}}
    fill = {"fill_id": "fill-1", "order_id": "order-1", "symbol": "SPY", "quantity": 2, "price": 100}
    conn.execute("INSERT INTO audit VALUES (?,?,?,?)", ("order-1", "order", "2026-08-17T13:30:00+00:00", json.dumps(order)))
    conn.execute("INSERT INTO audit VALUES (?,?,?,?)", ("fill-1", "fill", "2026-08-17T13:31:00+00:00", json.dumps(fill)))
    conn.commit(); conn.close()
    result = repair_database(path)
    assert result["orders_changed"] == 1
    conn = sqlite3.connect(path)
    assert conn.execute("select json_extract(payload,'$.status') from audit where event_type='order'").fetchone()[0] == "FILLED"
    assert conn.execute("select count(*) from audit where event_type='order_status'").fetchone()[0] == 1
    conn.close()


def test_store_deduplicates_feed_relabel_and_rejects_conflict(tmp_path):
    store = PaperStore(tmp_path / "bars.db")
    payload = json.loads(bar_payload("iex"))
    event_iex = "bar:alpaca:iex:SPY:1m:2026-08-17T13:30:00+00:00"
    event_sip = "bar:alpaca:sip:SPY:1m:2026-08-17T13:30:00+00:00"
    assert store.save_market_bar(event_iex, "SPY", "2026-08-17T13:30:00+00:00", payload, "2026-08-17T13:31:00+00:00")
    relabelled = dict(payload)
    relabelled["feed"] = "sip"
    assert not store.save_market_bar(event_sip, "SPY", "2026-08-17T13:30:00+00:00", relabelled, "2026-08-17T13:32:00+00:00")
    assert store.count_market_bars() == 1
    conflicting = json.loads(bar_payload("iex", 101))
    try:
        store.save_market_bar("bar:alpaca:iex:SPY:1m:2026-08-17T13:30:00+00:00", "SPY", "2026-08-17T13:30:00+00:00", conflicting, "2026-08-17T13:33:00+00:00")
    except ValueError as exc:
        assert "conflicting canonical" in str(exc)
    else:
        raise AssertionError("conflicting canonical bar was accepted")
    store.close()
