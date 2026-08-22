"""Device-safe, broker-free node7 storage recovery primitives.

The module plans and validates recovery.  It does not import broker clients and
does not start services.  Destructive device operations are exposed only as an
explicit, token-checked operation for a future operator invocation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from typing import Any


OLD_DEVICE = "mmcblk1"
OLD_UUID = "61ecb2a9-fbe6-42a5-8b96-3e6ab2507409"
STORAGE_LABEL = "AI_TRADER_STORAGE"
RECOVERY_STATES = (
    "REPLACEMENT_DEVICE_PENDING", "REPLACEMENT_DEVICE_IDENTIFIED",
    "FILESYSTEM_INITIALIZED", "STORAGE_SENTINEL_VALID", "RESCUE_RESTORED",
    "RESTORE_VALIDATED", "BROKER_RECONCILED", "RUNTIME_STORAGE_HEALTHY",
    "RESEARCH_DATA_PENDING", "RESEARCH_DATA_READY", "RECOVERY_COMPLETE",
)


@dataclass(frozen=True)
class DeviceInspection:
    device: str
    parent: str | None
    size_bytes: int
    model: str | None
    serial: str | None
    removable: bool
    mounted: bool
    filesystem_signatures: tuple[str, ...]
    root_device: bool
    loop_device: bool
    historical_failed_uuid: bool
    minimum_size_bytes: int
    safe: bool
    reasons: tuple[str, ...]

    @property
    def confirmation_token(self) -> str:
        material = f"{self.device}|{self.size_bytes}|{self.model or ''}|{self.serial or ''}"
        return hashlib.sha256(material.encode()).hexdigest()[:24]


def inspect_device(device: str, *, topology: dict[str, Any] | None = None,
                   minimum_size_bytes: int = 8 * 1024**3) -> DeviceInspection:
    """Inspect a device using injected topology in tests or safe sysfs tools later."""
    info = (topology or {}).get(device, {})
    path = Path(device)
    reasons: list[str] = []
    size = int(info.get("size_bytes", 0))
    model = info.get("model")
    serial = info.get("serial")
    parent = info.get("parent")
    mounted = bool(info.get("mounted", False))
    root = bool(info.get("root_device", False))
    loop = bool(info.get("loop_device", path.name.startswith("loop")))
    signatures = tuple(info.get("filesystem_signatures", ()))
    old_uuid = info.get("uuid") == OLD_UUID
    if not path.is_absolute() or not device.startswith("/dev/"):
        reasons.append("device must be an absolute /dev path")
    if not info and not path.exists():
        reasons.append("device does not exist or was not inspected")
    if root:
        reasons.append("device backs the current root or boot filesystem")
    if mounted:
        reasons.append("device or a partition is mounted")
    if loop:
        reasons.append("loop devices are prohibited")
    if size < minimum_size_bytes:
        reasons.append("device is smaller than the configured minimum")
    if old_uuid:
        reasons.append("historical failed filesystem UUID must not be reused")
    if path.name == OLD_DEVICE:
        reasons.append("historical failed device requires forensic mode and is not a replacement target")
    return DeviceInspection(device, parent, size, model, serial, bool(info.get("removable", False)), mounted,
                             signatures, root, loop, old_uuid, minimum_size_bytes, not reasons, tuple(reasons))


def confirmation_token(inspection: DeviceInspection) -> str:
    return inspection.confirmation_token


def require_destructive_confirmation(inspection: DeviceInspection, *, apply: bool,
                                     confirm_device: str | None, token: str | None) -> None:
    if not apply:
        raise PermissionError("destructive operation requires --apply")
    if not inspection.safe:
        raise PermissionError("unsafe device: " + "; ".join(inspection.reasons))
    if confirm_device != inspection.device:
        raise PermissionError("--confirm-device must exactly match the inspected device")
    if token != inspection.confirmation_token:
        raise PermissionError("device confirmation token mismatch")


def storage_fstab_line(uuid: str, mountpoint: str = "/mnt/storage") -> str:
    if not uuid or uuid.lower() == OLD_UUID:
        raise ValueError("old failed filesystem UUID cannot be used")
    return f"UUID={uuid} {mountpoint} ext4 defaults,nofail 0 2"


def validate_fstab_text(text: str, *, mountpoint: str = "/mnt/storage") -> dict[str, Any]:
    active = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) >= 2 and fields[1] == mountpoint:
            active.append(fields)
    old_active = any(OLD_UUID in " ".join(fields) for fields in active)
    return {"active_mount_entries": len(active), "exactly_one": len(active) == 1,
            "old_uuid_active": old_active, "valid": len(active) <= 1 and not old_active}


def verify_sqlite_tree(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    results: dict[str, Any] = {}
    for path in sorted(root.rglob("*.db")) if root.exists() else []:
        try:
            connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            result = connection.execute("PRAGMA quick_check").fetchone()[0]
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            connection.close()
            results[str(path.relative_to(root))] = {"quick_check": result, "tables": tables, "healthy": result == "ok"}
        except (OSError, sqlite3.Error) as exc:
            results[str(path.relative_to(root))] = {"healthy": False, "error": f"{type(exc).__name__}: {exc}"}
    return results


def verify_rescue_bundle(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    required = {name: (root / name).is_dir() for name in ("state", "config", "results")}
    sqlite = verify_sqlite_tree(root)
    hashes = root / "SHA256SUMS"
    hash_status = "NOT_PRESENT"
    if hashes.exists():
        failures = []
        for line in hashes.read_text(encoding="utf-8").splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) != 2:
                failures.append("malformed SHA256SUMS line")
                continue
            digest, name = parts
            target = root / name.lstrip("*")
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                failures.append(name)
        hash_status = "OK" if not failures else {"status": "FAILED", "failures": failures}
    healthy = all(required.values()) and all(item.get("healthy") for item in sqlite.values()) and hash_status in ("OK", "NOT_PRESENT")
    return {"status": "RESCUE_VALID" if healthy else "RESCUE_INVALID", "root": str(root), "required_paths": required, "sqlite": sqlite, "hashes": hash_status, "broker_orders_possible": False}


def validate_restore_destination(destination: str | Path, *, require_mount: bool = True) -> dict[str, Any]:
    from ai_trader.paper_trading.storage import PersistentStoragePreflight
    report = PersistentStoragePreflight(destination, require_mount=require_mount).check()
    return {"preflight": report.as_dict(), "valid": report.operational_ready}


def restore_runtime_tree(source: str | Path, destination: str | Path, *, dry_run: bool = True,
                         require_mount: bool = True) -> dict[str, Any]:
    source, destination = Path(source), Path(destination)
    rescue = verify_rescue_bundle(source)
    target = validate_restore_destination(destination, require_mount=require_mount)
    result = {"source": str(source), "destination": str(destination), "dry_run": dry_run,
              "rescue": rescue, "destination_preflight": target, "broker_orders_possible": False}
    if rescue["status"] != "RESCUE_VALID":
        result["status"] = "RESCUE_INVALID"
        result["error"] = "rescue validation failed"
        return result
    if not target["valid"]:
        result["error"] = "destination persistent-storage preflight failed"
        return result
    if not dry_run:
        for name in ("state", "config", "results"):
            src, dst = source / name, destination / name
            if dst.exists():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copytree(src, dst)
            shutil.copystat(src, dst, follow_symlinks=False)
        result["status"] = "RESTORED"
    else:
        result["status"] = "DRY_RUN_VALID"
    result["sqlite"] = verify_sqlite_tree(destination)
    return result


def recovery_status(root: str | Path, *, rescue: str | Path | None = None,
                    checkpoint: str | Path | None = None) -> dict[str, Any]:
    from ai_trader.paper_trading.storage import PersistentStoragePreflight
    storage = PersistentStoragePreflight(root, require_mount=False).check().as_dict()
    result: dict[str, Any] = {"storage": storage, "broker_reconciliation": "READ_ONLY_NOT_RUN", "research_data": "NOT_CHECKED", "runtime_ready": bool(storage.get("operational_ready")), "broker_orders_possible": False}
    if rescue:
        result["rescue"] = verify_rescue_bundle(rescue)
    if checkpoint and Path(checkpoint).exists():
        result["checkpoint"] = json.loads(Path(checkpoint).read_text(encoding="utf-8"))
    return result


def save_checkpoint(path: str | Path, state: str, *, evidence: dict[str, Any] | None = None) -> None:
    if state not in RECOVERY_STATES:
        raise ValueError(f"unknown recovery state: {state}")
    payload = {"state": state, "updated_at": datetime.now(timezone.utc).isoformat(), "evidence": evidence or {}}
    Path(path).write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
