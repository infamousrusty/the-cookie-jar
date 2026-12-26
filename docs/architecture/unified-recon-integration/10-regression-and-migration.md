# 10 — Regression and backward-compatibility plan

## 1. Current contracts (frozen unless the owner approves a change)

| Contract | Current definition (verified) | Programme rule |
| --- | --- | --- |
| Add-on options | `transport`, `node_id`, `name`, `mqtt_connection`, `mqtt_service_provider`, `mqtt_host`, `mqtt_port`, `mqtt_username`, `mqtt_password`, `mqtt_ca_cert`, `mqtt_client_cert`, `mqtt_client_key`, `mac_mode`, `mac_hash_key`, `min_rssi`, `drop_randomised`, `ble_discover_interval`, `attacks_enabled`, `legal_region`, `receiver_enabled`, `receiver_tls_cert`, `receiver_tls_key`, `receiver_retention_days`, `receiver_trusted_proxies` (+ #83/#88 keys [B0]) | No rename, no meaning change. New: `persist_live_observations` (PR-04). `receiver_enabled` keeps meaning "upload listener on" |
| Persisted data | `/data/options.json` (Supervisor), `bridge.toml`, `receiver.toml` (rendered), `mac_hash.key`, acceptance ledger, audit log, receiver state JSON, archive tree, SQLite v9 | Paths unchanged. New: `devices.json`. DB v10, v11 additive |
| MQTT topics | `docs/mqtt-topics.md` tree under `biscuit/<node_id>/` | Unchanged; additive `dev/<device_id>/…` |
| Entities | Bridge discovery unique ids; integration entity ids (`bridge/tests/test_discovery.py`, `tests/ha_integration/test_setup.py`) | Unchanged (snapshot test). Two were replaced once, in 1.0.0-alpha.10: "Last BT observation" and "Last Wi-Fi AP" over MQTT, because Home Assistant's recorder kept what they showed |
| Integration API | Services `run_command`, `stop_scan`, `start_bt_scan` [B0]; WS `biscuit_recon/devices`, `biscuit_recon/command` [B0] | Unchanged |
| App browser API | `/app/api/*` | Additive routes. The legacy page's `/api/state` and `/api/command` were removed in 1.0.0-alpha.8 (separate roadmap item) |
| Audit log format | JSON lines, version 2 ([the audit log](../../audit-log.md)) | Additive fields only |
| UI behaviour | Overview, Devices [B0], data views [B0] | Additive sections |

## 2. Potentially breaking changes in the programme

| Change | Why necessary | Who is affected | Migration | Transitional behaviour | Backup | Rollback | Validation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Runner split into sessions (PR-02) | Multi-device | Every install (internal) | None | Identical publishes (snapshot) | — | Revert PR; no data written | Compat snapshot, HIL |
| DB v9→v10 (PR-04) | Live batches | Installs with receiver DB | Additive columns, idempotent; resumable | Old rows `kind='upload'` | Supervisor backup before upgrade (recommended in release notes) | Restore backup; the newer-schema guard, which is already in place, prevents silent misuse | Upgrade fixture, interrupted migration |
| DB v10→v11 (PR-07) | Surveys | Same | Additive tables | — | Same | Same (guard now active) | Same |
| Receiver service starts when persistence on and listener off (PR-04) | Persistence without exposure | Installs enabling the new option | None | Listener still governed by `receiver_enabled` | — | Turn option off | Packaging tests both flags |
| Manifest `uart`/`udev` (PR-05) | Serial | Every install on update | Supervisor shows the changed access | No device touched until bound | — | Revert release | Smoke + rating review |
| `cmd/result` gains `correlation_id` (PR-03) | Tracing | MQTT consumers | None | Field optional | — | — | Topic snapshot |
| Audit lines gain `device_id`, `correlation_id` (PR-03) | Multi-device audit | Readers of the audit file | None | Readers tolerate extra keys (verify existing readers) | — | — | Ledger/audit tests |

No programme PR removes functionality. Retiring the legacy page of `webui.py`
was a separate, already-roadmapped item, done in 1.0.0-alpha.8; that module
stays as the interface's listener.

## 3. Upgrade and downgrade

- **Upgrade path tested:** alpha.6 `/data` fixture (rendered configs, ledger,
  key, receiver state, DB v9 with ~10k rows) → each programme release image;
  start must show no finding except those expected, and all rows remain.
- **Downgrade:** not supported across a DB schema bump without restoring a
  backup. The guard for it is in place before the first bump: the receiver
  leaves an index or a state file with a higher version than it knows as it is,
  refuses what would change it and shows `STO-05`
  ([what still works](../../../receiver/README.md#data-from-a-newer-release)).
  It holds as long as every release writes the version as a whole number where it
  is now, and raises the index's when the files of the archive change.
  Releases before the one that brought the guard do not have it, so going back
  to one of those still takes a backup. PR-04 makes every migration step
  idempotent, and the release notes for the first release containing it tell
  users to take a backup first.
- **Registry downgrade:** an older app ignores `devices.json`; serial devices
  simply are not managed.

## 4. Destructive operations needing explicit owner approval

- Any change that deletes rows outside retention (e.g. rebuilding the index).
- Removing or renaming an option, topic, entity, service or WebSocket
  command.
- Changing a default that weakens privacy (e.g. persistence on by default).
- Mapping intrusive verbs for any new adapter.
