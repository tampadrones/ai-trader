import json
import sqlite3

import pytest

from ai_trader.recovery import (
    OLD_UUID,
    RECOVERY_STATES,
    inspect_device,
    require_destructive_confirmation,
    restore_runtime_tree,
    save_checkpoint,
    storage_fstab_line,
    validate_fstab_text,
    verify_rescue_bundle,
)
from ai_trader.paper_trading.storage import initialize_storage


TABLES = (
    "CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE processed(event_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL)",
    "CREATE TABLE audit(event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL)",
    "CREATE TABLE market_bars(event_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, timestamp TEXT NOT NULL, payload TEXT NOT NULL, received_at TEXT NOT NULL, canonical_key TEXT)",
)


def make_rescue(root):
    for name in ("state", "config", "results"):
        (root / name).mkdir(parents=True)
    db = root / "state/paper.db"
    connection = sqlite3.connect(db)
    for statement in TABLES:
        connection.execute(statement)
    connection.commit()
    connection.close()
    return root


def make_destination(root):
    initialize_storage(root, installation_id="replacement")
    (root / "state/paper_trader").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "results").mkdir()
    db = root / "state/paper_trader/paper.db"
    connection = sqlite3.connect(db)
    for statement in TABLES:
        connection.execute(statement)
    connection.commit()
    connection.close()
    return root


def test_device_root_mounted_loop_and_old_uuid_are_rejected():
    for device in ("/dev/mmcblk0", "/dev/sda", "/dev/nvme0n1"):
        inspection = inspect_device(device, topology={device: {"size_bytes": 20 * 1024**3, "root_device": True}})
        assert inspection.safe is False
    mounted = inspect_device("/dev/sdb", topology={"/dev/sdb": {"size_bytes": 20 * 1024**3, "mounted": True}})
    assert "mounted" in " ".join(mounted.reasons)
    old = inspect_device("/dev/sdc", topology={"/dev/sdc": {"size_bytes": 20 * 1024**3, "uuid": OLD_UUID}})
    assert old.historical_failed_uuid is True
    assert old.safe is False


def test_device_confirmation_requires_apply_exact_device_and_token():
    inspection = inspect_device("/dev/sdb", topology={"/dev/sdb": {"size_bytes": 20 * 1024**3, "model": "SSD", "serial": "safe"}})
    with pytest.raises(PermissionError):
        require_destructive_confirmation(inspection, apply=False, confirm_device=None, token=None)
    with pytest.raises(PermissionError):
        require_destructive_confirmation(inspection, apply=True, confirm_device="/dev/sdc", token=inspection.confirmation_token)
    with pytest.raises(PermissionError):
        require_destructive_confirmation(inspection, apply=True, confirm_device="/dev/sdb", token="wrong")
    require_destructive_confirmation(inspection, apply=True, confirm_device="/dev/sdb", token=inspection.confirmation_token)


def test_fstab_generation_rejects_old_uuid_and_duplicate_mounts():
    line = storage_fstab_line("new-uuid")
    assert "new-uuid" in line
    assert validate_fstab_text(line)["valid"] is True
    assert validate_fstab_text(line + "\n" + line)["valid"] is False
    with pytest.raises(ValueError):
        storage_fstab_line(OLD_UUID)


def test_rescue_validation_and_restore_are_dry_run_and_broker_free(tmp_path):
    rescue = make_rescue(tmp_path / "rescue")
    destination = make_destination(tmp_path / "destination")
    assert verify_rescue_bundle(rescue)["status"] == "RESCUE_VALID"
    result = restore_runtime_tree(rescue, destination, dry_run=True, require_mount=False)
    assert result["status"] == "DRY_RUN_VALID"
    assert result["broker_orders_possible"] is False


def test_failed_rescue_blocks_restore(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    result = restore_runtime_tree(bad, tmp_path / "destination", dry_run=True, require_mount=False)
    assert result["status"] not in {"DRY_RUN_VALID", "RESTORED"}
    assert result["broker_orders_possible"] is False


def test_checkpoint_states_are_explicit_and_fail_closed(tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    save_checkpoint(checkpoint, "REPLACEMENT_DEVICE_IDENTIFIED", evidence={"device": "/dev/sdb"})
    payload = json.loads(checkpoint.read_text())
    assert payload["state"] in RECOVERY_STATES
    with pytest.raises(ValueError):
        save_checkpoint(checkpoint, "UNKNOWN")
