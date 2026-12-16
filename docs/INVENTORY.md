# Upgrade, back up and restore a Wavefront inventory

[Documentation](README.md) / Inventory recovery

Wavefront keeps device registrations, displays and spaces in `inventory.sqlite3` in the engine data directory. **Back up the entire directory before upgrading.** The database alone cannot restore camera maps, per-device settings, presets, pairing keys or the WLED identity. Keep copies private. They include hardware addresses and may contain credentials.

## Before and after an upgrade

1. Record the running version and stop Wavefront Engine. On Home Assistant OS, create a backup that includes the Wavefront app and its data. If the installed app ID ends in `_govee_h6870_engine`, [transfer its data to the new app](HOME_ASSISTANT.md#move-the-app-data). For a standalone installation, copy the whole data directory and keep any external options and pairing files with the backup. Keep the previous build available.
2. Upgrade the engine using the same data directory and driver configuration. Use one engine per directory on local storage that supports SQLite locking and hard links. The Home Assistant app uses its own private `/data`.
3. Start the engine. When the database is absent, Wavefront reads any existing `devices.json`, version 2 `displays.json` and version 1 `spaces.json`. It validates the inventory, commits a staging database and publishes it in one step. An interrupted import can be retried by restarting. Empty installations start with an empty inventory.
4. Compare device order, display membership, maps, space placements and Music Assistant destinations with the previous installation. Check the Web UI or read `/api/devices`, `/api/displays` and `/api/spaces`. A display with missing outputs retains the original bindings for repair. Check the same items again after a restart.

The original files remain unchanged and become stale as soon as you edit the inventory. **Do not delete the database to troubleshoot a missing device.** That would reimport the old files on the next start. Configuration seeds and automatic discovery still run and can register a removed device again. Check both if a device returns.

This migration preserves current `device:`, `display:` and `space:` identities. It does not translate the retired Groups format. Use a current display catalog before switching storage. The paired Hue host retires obsolete whole-area registrations during import without editing the originals.

## Export a portable inventory

Run the following in the server's Python environment. Substitute the engine data directory and a new destination with an existing parent directory.

```bash
python -m govee_h6870.engine.inventory_export --data-dir ./lights-state ./saved-inventory
```

For the standalone engine wheel, use `python -m govee_h6870_engine.engine.inventory_export` with the same arguments. The command reads one committed snapshot without starting drivers. It writes all three JSON files together and refuses an existing destination. Driver options are included. Protect the export accordingly.

To import, put the three files in a **fresh** data directory. Copy matching [maps, placement files, settings and identities](ARCHITECTURE.md#saved-files) from a stopped installation as needed. Restore the same driver configuration and start Wavefront against that directory. Existing databases always take precedence over JSON. A second running copy with the same identities can compete for lights or audio.

## Recover or roll back

- **Import fails.** The error identifies the invalid source or missing driver. Keep the originals, repair a copy and retry. Resolve duplicate IDs and unsupported catalog versions before starting again.
- **An edit was interrupted.** Restart with the directory intact, including any SQLite journal. A device removal and all affected display edits commit together. A space can still reference a retired display and show a repair warning.
- **Another writer changed the inventory.** Stop the extra instance. Restart the intended engine to read the last committed version before retrying the edit.
- **A database is damaged or has an unsupported schema.** Stop the engine and preserve the failing directory. Use a matching build or restore a complete known-good backup into a clean directory. Avoid mixing database and journal files from different backups.
- **Return to the previous JSON release.** Stop Wavefront and preserve the upgraded installation separately. Restore the pre-upgrade build with its matching backup, including the app data on Home Assistant OS. This returns to the backup date. To keep newer inventory edits on a compatible version 2 display release, export with the upgraded build first and use the exported files with a matching copy of the maps and settings in a separate directory. Verify the result before discarding either copy.
