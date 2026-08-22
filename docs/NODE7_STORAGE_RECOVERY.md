# Node7 Storage Recovery Runbook

Status: preparation only. Node7 is `MAINTENANCE_BLOCKED_STORAGE`; this document and its helpers must be executed only during an approved future maintenance window.

## Safety invariants

Never access `/dev/mmcblk1`, mount it, run `fsck`, deploy, or start ai-trader as part of preparation. The failed filesystem UUID `61ecb2a9-fbe6-42a5-8b96-3e6ab2507409` must never be reused. Prefer a healthy SSD; the workload includes SQLite WAL files, research databases, market data, and artifact generation.

All helpers default to dry-run or read-only behavior. No `--yes` shortcut exists. Destructive preparation requires an explicit device, `--apply`, an exact repeated device argument, and a token derived from device, size, model, and serial.

## Checkpoint state machine

`REPLACEMENT_DEVICE_PENDING` → `REPLACEMENT_DEVICE_IDENTIFIED` → `FILESYSTEM_INITIALIZED` → `STORAGE_SENTINEL_VALID` → `RESCUE_RESTORED` → `RESTORE_VALIDATED` → `BROKER_RECONCILED` → `RUNTIME_STORAGE_HEALTHY` → `RESEARCH_DATA_PENDING` → `RESEARCH_DATA_READY` → `RECOVERY_COMPLETE`.

Every failed checkpoint stops progression. Checkpoint metadata is written only to an explicitly chosen maintenance path, never implicitly to the operational trading database.

## 1. Identify and initialize replacement storage

1. Physically identify the new SSD and record path, parent, size, model, serial, removable flag, mount state, filesystem signatures, and root/boot device topology.
2. Run `scripts/prepare_replacement_storage.py --device /dev/<replacement>` with no `--apply`. Refuse root/boot disks, mounted devices, loop devices, undersized devices, and the historical failed device/UUID.
3. Review the printed confirmation token and partition plan. The frozen layout is GPT, one aligned data partition, ext4, label `AI_TRADER_STORAGE`, and a new UUID.
4. In the approved maintenance window only, repeat with `--apply --confirm-device ... --token ...`. The operator must independently verify the device identity immediately before formatting.
5. Mount the new filesystem first at `/mnt/ai-trader-recovery`, not `/mnt/storage`. Confirm source, ext4 type, label, new UUID, capacity, write/fsync probe, and reserve capacity.
6. Initialize the official `.ai-trader-storage` sentinel with the existing `initialize_storage` helper. Do not hand-edit sentinel JSON. Confirm the replacement installation identity and schema are accepted by persistent-storage preflight.

## 2. Validate and restore rescue data

1. On fieldvision, the local-only rescued bundle is `/mnt/ssd/aitrader/recovery/node7-20260821/`. Validate it with `scripts/verify_rescue_bundle.py`. The historical node7-local source `/home/apox/ai-trader-rescue-20260821` and remote fallback `10.0.0.36:/home/apox/ai-trader-rescue-20260821` remain documented evidence sources. If a transfer is needed, authenticate it separately; never hard-code credentials.
2. Verify `SHA256SUMS` when present and run SQLite `PRAGMA quick_check` on every rescued database. The helper never changes the rescue.
3. Run `scripts/restore_runtime_storage.py --source ... --destination /mnt/ai-trader-recovery` first without `--apply`. Destination must pass sentinel, mount, writable, filesystem, and database preflight. Restore only `state/`, `config/`, and `results/`; the large research datasets were not rescued and are not fabricated.
4. After review, a future operator may use explicit `--apply`. The tool does not start services. Ownership, modes, timestamps, secret-file existence, and restrictive permissions must then be checked without printing secret contents.
5. Run `scripts/validate_restored_runtime.py` against the restored copy and inspect lifecycle, positions, reconciliations, portfolio/risk state, schema, and `LIVE` disabled. Historical validation and defect classifications must remain present.

## 3. fstab and reboot safety

1. Generate, do not install, the line with `scripts/generate_storage_fstab.py --uuid <NEW_UUID> --print`. It emits `UUID=<NEW_UUID> /mnt/storage ext4 defaults,nofail 0 2` and rejects the failed UUID.
2. Before any future install, back up `/etc/fstab`, validate syntax, and ensure exactly one active `/mnt/storage` line. The old failed entry remains disabled; never uncomment it.
3. Only after the new filesystem has been tested at `/mnt/ai-trader-recovery` should the mountpoint be changed and `mount -a` considered.
4. Keep ai-trader stopped and its container restart policy disabled. Reboot only after sentinel, restore, SQLite, fstab, and checkpoint validation. After reboot confirm `/mnt/storage` comes from the new UUID, then rerun storage preflight. A reboot must not implicitly restart trading.

## 4. Runtime and broker reconciliation

Before any controlled restart, run `scripts/node7_recovery_status.py` and validate storage, restored SQLite, schema, lifecycle, and database integrity. Perform read-only reconciliation: Alpaca PAPER positions/open orders/account state and OANDA PRACTICE positions/trades/pending orders/account metadata. Any mismatch enters reconciliation halt; no corrective order is automatic. Start the application manually only after the broker gate, storage gate, database gate, and `LIVE`-disabled gate all pass. Restore automatic Compose restart only in a later, separately approved step.

## 5. Research data and discovery binding

After operational recovery is healthy, create the frozen request with `scripts/prepare_research_acquisition_manifest.py`. It specifies protocol `strategy-discovery-v1` 1.1.0, fingerprint `6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526`, minimum 390 calendar days, five OANDA M1 FX pairs with mid/bid/ask, SPY Alpaca IEX raw 1Min, and SPY IEX 1Day adjustment `all`. This helper does not acquire data.

At acquisition time compute the end from the last eligible completed provider bar and the start with enough margin for 390 days. Generate new immutable dataset IDs and manifests; validate ordering, duplicates, conflicts, gap classes, provenance, fields, and fingerprints. Bind those IDs to the unchanged V1.1 protocol in a separate execution manifest. Do not execute discovery during recovery and do not open the final holdout.

## 6. Status and final conditions

`scripts/node7_recovery_status.py` is non-destructive and reports storage, rescue, checkpoint, research-data, broker-reconciliation, runtime-readiness, and `broker_orders_possible=false`. The final `RECOVERY_COMPLETE` state requires healthy replacement storage and sentinel, validated restore, read-only broker reconciliation, controlled restart/Compose validation, all required datasets and manifests, reproducible research DB, zero research-caused broker orders, and `LIVE` disabled.
