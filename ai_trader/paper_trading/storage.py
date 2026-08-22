"""Fail-closed persistent-storage identity and health checks.

This module deliberately has no broker imports.  It is safe to use from
startup helpers and restore-validation tools without creating orders.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import uuid


SENTINEL_NAME = ".ai-trader-storage"
SENTINEL_SCHEMA = 1
REQUIRED_DB_RELATIVE = ("state/paper_trader/paper.db",)
REQUIRED_TABLES = {"state", "processed", "audit", "market_bars"}


class StorageFaultHalt(RuntimeError):
    """Sticky halt raised when persistence fails during an operational cycle."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class StorageReport:
    status: str
    root: str
    mount_valid: bool
    sentinel_valid: bool
    writable: bool
    db_health: str
    schema_compatible: bool
    operational_ready: bool
    last_error: str | None = None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class PersistentStoragePreflight:
    """Validate intended durable storage without creating operational state."""

    def __init__(self, root: str | Path, *, require_mount: bool = True,
                 sentinel_name: str = SENTINEL_NAME,
                 required_databases: tuple[str, ...] = REQUIRED_DB_RELATIVE):
        self.root = Path(root)
        self.require_mount = require_mount
        self.sentinel_path = self.root / sentinel_name
        self.required_databases = required_databases
        self._last_error: str | None = None

    def _mount_valid(self) -> bool:
        if not self.root.is_dir():
            return False
        if not self.require_mount:
            return True
        # ismount handles normal mounts and bind mounts.  The device check is
        # intentionally supplementary: bind mounts may share st_dev.
        return os.path.ismount(self.root)

    def _sentinel_valid(self) -> bool:
        try:
            value = json.loads(self.sentinel_path.read_text(encoding="utf-8"))
            return (
                value.get("schema") == SENTINEL_SCHEMA
                and isinstance(value.get("installation_id"), str)
                and bool(value.get("installation_id"))
                and isinstance(value.get("created_at"), str)
            )
        except (OSError, ValueError, TypeError):
            return False

    def _write_probe(self) -> tuple[bool, str | None]:
        probe_dir = self.root / ".health"
        probe = probe_dir / f"storage-probe-{uuid.uuid4().hex}"
        try:
            probe_dir.mkdir(mode=0o750, exist_ok=True)
            with probe.open("xb") as handle:
                handle.write(b"ai-trader-storage-probe\n")
                handle.flush()
                os.fsync(handle.fileno())
            probe.unlink()
            try:
                fd = os.open(probe_dir, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                # Directory fsync is not available on every supported FS;
                # the file fsync remains mandatory.
                pass
            return True, None
        except OSError as exc:
            try:
                probe.unlink(missing_ok=True)
            except OSError:
                pass
            return False, f"{type(exc).__name__}: {exc}"

    def _database_health(self) -> tuple[str, bool, str | None]:
        for relative in self.required_databases:
            path = self.root / relative
            if not path.is_file():
                return "UNAVAILABLE", False, f"missing database: {relative}"
            try:
                uri = f"file:{path}?mode=rw"
                connection = sqlite3.connect(uri, uri=True, timeout=2)
                try:
                    result = connection.execute("PRAGMA quick_check").fetchone()[0]
                    tables = {row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )}
                finally:
                    connection.close()
                if result != "ok":
                    return "UNHEALTHY", False, f"{relative}: quick_check={result}"
                if not REQUIRED_TABLES.issubset(tables):
                    return "SCHEMA_UNSUPPORTED", False, f"{relative}: required tables missing"
            except (OSError, sqlite3.Error) as exc:
                text = str(exc).lower()
                health = "READ_ONLY" if "readonly" in text or "read-only" in text else "IO_ERROR"
                return health, False, f"{relative}: {type(exc).__name__}: {exc}"
        return "OK", True, None

    def check(self) -> StorageReport:
        if not self.root.is_dir():
            return StorageReport("UNAVAILABLE", str(self.root), False, False, False,
                                 "UNAVAILABLE", False, False, "persistent root is absent")
        mount_valid = self._mount_valid()
        sentinel_valid = self._sentinel_valid()
        if not mount_valid:
            return StorageReport("UNEXPECTED_FILESYSTEM", str(self.root), False,
                                 sentinel_valid, False, "NOT_CHECKED", False, False,
                                 "expected persistent mount is absent")
        if not sentinel_valid:
            return StorageReport("UNAVAILABLE", str(self.root), True, False, False,
                                 "NOT_CHECKED", False, False, "storage sentinel missing or invalid")
        writable, write_error = self._write_probe()
        if not writable:
            error_text = (write_error or "").lower()
            return StorageReport("READ_ONLY" if any(token in error_text for token in ("permission", "read-only", "readonly")) else "IO_ERROR",
                                 str(self.root), True, True, False, "NOT_CHECKED", False,
                                 False, write_error)
        db_health, schema_ok, db_error = self._database_health()
        if not schema_ok:
            return StorageReport("DATABASE_UNHEALTHY", str(self.root), True, True, True,
                                 db_health, False, False, db_error)
        return StorageReport("HEALTHY", str(self.root), True, True, True, "OK", True, True)


class StorageRuntimeGuard:
    """Cheap runtime write guard; faults are sticky until operator restart."""

    def __init__(self, preflight: PersistentStoragePreflight, report: StorageReport | None = None):
        self.preflight = preflight
        self.report = report or preflight.check()
        self.halt_active = not self.report.operational_ready
        self.last_error = self.report.last_error

    def probe(self) -> bool:
        if self.halt_active:
            return False
        writable, error = self.preflight._write_probe()
        if not writable:
            self.mark_fault("STORAGE_FAULT_HALT", error)
            return False
        return True

    def mark_fault(self, reason: str, error: str | None = None) -> None:
        self.halt_active = True
        self.last_error = error or reason
        self.report = StorageReport("STORAGE_FAULT_HALT", str(self.preflight.root),
                                    self.report.mount_valid, self.report.sentinel_valid,
                                    False, self.report.db_health,
                                    self.report.schema_compatible, False, self.last_error)

    def status(self) -> dict[str, object]:
        value = self.report.as_dict()
        value["halt_active"] = self.halt_active
        value["last_error"] = self.last_error
        return value


def is_storage_error(exc: BaseException) -> bool:
    if isinstance(exc, (OSError, sqlite3.Error)):
        text = str(exc).upper()
        return isinstance(exc, OSError) or any(token in text for token in (
            "SQLITE_IOERR", "DATABASE IS READONLY", "READ-ONLY", "SQLITE_FULL",
            "DISK I/O", "I/O ERROR", "NO SPACE",
        ))
    return False


def initialize_storage(root: str | Path, *, installation_id: str | None = None) -> Path:
    """Explicitly initialize replacement storage; never called implicitly."""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    sentinel = base / SENTINEL_NAME
    if sentinel.exists():
        raise FileExistsError(f"storage sentinel already exists: {sentinel}")
    payload = {"schema": SENTINEL_SCHEMA, "installation_id": installation_id or uuid.uuid4().hex,
               "created_at": _utc_now(), "purpose": "ai-trader durable storage"}
    with sentinel.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return sentinel


def validate_restored_tree(root: str | Path) -> dict[str, object]:
    """Validate a rescued/replacement tree without starting the runtime."""
    preflight = PersistentStoragePreflight(root, require_mount=False)
    report = preflight.check()
    result: dict[str, object] = {
        "storage": report.as_dict(),
        "broker_orders_possible": False,
        "required_paths": {
            relative: (Path(root) / relative).exists()
            for relative in ("state", "config", "results")
        },
        "sqlite_checks": {"paper.db": report.db_health},
        "schema_checks": {"paper.db": report.schema_compatible},
    }
    lifecycle_path = Path(root) / "state/paper_trader/paper.db"
    if lifecycle_path.exists():
        try:
            connection = sqlite3.connect(f"file:{lifecycle_path}?mode=ro", uri=True)
            rows = dict(connection.execute("SELECT key,value FROM state"))
            connection.close()
            lifecycle = json.loads(rows.get("strategy_lifecycle", "{}"))
            result["strategy_lifecycle"] = lifecycle
            result["live_disabled"] = True
            ledger = json.loads(rows.get("ledger", "{}"))
            result["logical_positions"] = ledger.get("positions", {})
            result["reconciliation_state_present"] = "dual_reconciliations" in rows
        except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
            result["restore_error"] = f"{type(exc).__name__}: {exc}"
    return result
