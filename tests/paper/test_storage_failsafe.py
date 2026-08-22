import json
import sqlite3

import pytest

from ai_trader.paper_trading.storage import (
    PersistentStoragePreflight,
    StorageRuntimeGuard,
    initialize_storage,
    validate_restored_tree,
)


TABLES = (
    "CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE processed(event_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)",
    "CREATE TABLE audit(event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL)",
    "CREATE TABLE market_bars(event_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL, received_at TEXT NOT NULL, canonical_key TEXT)",
)


def make_tree(tmp_path):
    root = tmp_path / "storage"
    initialize_storage(root, installation_id="replacement-test")
    (root / "state/paper_trader").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "results").mkdir()
    (root / "research").mkdir()
    db = root / "state/paper_trader/paper.db"
    connection = sqlite3.connect(db)
    for statement in TABLES:
        connection.execute(statement)
    connection.execute("INSERT INTO state VALUES (?, ?)", ("strategy_lifecycle", json.dumps({"live_data_validation": "VALIDATION_COMPLETE"})))
    connection.execute("INSERT INTO state VALUES (?, ?)", ("ledger", json.dumps({"positions": {}})))
    connection.commit()
    connection.close()
    return root


def test_valid_replacement_storage_passes_without_mount(tmp_path):
    report = PersistentStoragePreflight(make_tree(tmp_path), require_mount=False).check()
    assert report.status == "HEALTHY"
    assert report.operational_ready is True
    assert report.sentinel_valid is True


def test_missing_mount_and_plain_root_directory_fail_closed(tmp_path):
    root = tmp_path / "plain"
    root.mkdir()
    report = PersistentStoragePreflight(root).check()
    assert report.status == "UNEXPECTED_FILESYSTEM"
    assert report.operational_ready is False


def test_missing_and_wrong_sentinel_fail(tmp_path):
    root = make_tree(tmp_path)
    (root / ".ai-trader-storage").unlink()
    assert PersistentStoragePreflight(root, require_mount=False).check().operational_ready is False
    (root / ".ai-trader-storage").write_text(json.dumps({"schema": 999}))
    assert PersistentStoragePreflight(root, require_mount=False).check().sentinel_valid is False


def test_database_quick_check_and_schema_are_required(tmp_path):
    root = make_tree(tmp_path)
    db = root / "state/paper_trader/paper.db"
    connection = sqlite3.connect(db)
    connection.execute("DROP TABLE audit")
    connection.commit()
    connection.close()
    report = PersistentStoragePreflight(root, require_mount=False).check()
    assert report.status == "DATABASE_UNHEALTHY"
    assert report.schema_compatible is False


def test_write_probe_failure_blocks_and_guard_is_sticky(tmp_path, monkeypatch):
    root = make_tree(tmp_path)
    preflight = PersistentStoragePreflight(root, require_mount=False)
    monkeypatch.setattr(preflight, "_write_probe", lambda: (False, "OSError: read-only filesystem"))
    report = preflight.check()
    assert report.status == "READ_ONLY"
    guard = StorageRuntimeGuard(preflight, report)
    assert guard.probe() is False
    assert guard.status()["halt_active"] is True


def test_restore_validator_never_allows_broker_orders(tmp_path):
    result = validate_restored_tree(make_tree(tmp_path))
    assert result["broker_orders_possible"] is False
    assert result["storage"]["db_health"] == "OK"
    assert result["live_disabled"] is True


def test_corrupt_database_fails_closed(tmp_path):
    root = make_tree(tmp_path)
    (root / "state/paper_trader/paper.db").write_bytes(b"not sqlite")
    report = PersistentStoragePreflight(root, require_mount=False).check()
    assert report.operational_ready is False
    assert report.db_health in {"IO_ERROR", "UNHEALTHY"}


def test_compose_requires_application_storage_root_validation():
    compose = open("docker-compose.yml", encoding="utf-8").read()
    assert "AI_TRADER_STORAGE_ROOT" in compose
    assert ":/mnt/storage" in compose
