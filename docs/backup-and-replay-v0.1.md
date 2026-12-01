# Replay selection and database recovery v0.1

## Replay selection
- Overlapping cuts are rejected, including duplicates. Touching boundaries are allowed.
- A single complete, uninterrupted clock-hour (e.g. 18:00–19:00) becomes the full-hour product at R$50. The server enforces this for quote and checkout, with combined MP4 delivery. Separate cuts totaling 60 minutes and non-aligned intervals are not reclassified. Historical orders retain their agreed selection and price.
- The selection warning is displayed beside the markers. Replacing existing cuts via the explicit full-hour button requires confirmation.

## Backup
- The scheduled maintenance service creates and verifies a SQLite snapshot and operational settings before applying retention. If backup fails, cleanup does not run and the maintenance loop retries. Default schedule remains configurable in the admin panel. Run one manual snapshot after installing the update.
- SQLite online backup API captures committed WAL data. SHA-256 checksums and SQLite integrity checks validate the snapshot. Temporary snapshot directories are not eligible for restoration. Fourteen daily snapshots are retained; manually created snapshots are not automatically removed.
- Default location: `storage/backups/`, private directory mode 0700. Files are mode 0600. `ARENA_BACKUP_DIR` can point to a dedicated private directory on a separate physical disk outside the repository. Use the same environment for the maintenance service, admin, API and restore CLI. Before production, arrange a real second copy and check the destination is mounted; a copy on the original disk does not protect against disk failure.
- Only the orders database and operational settings (recording start/end, maintenance) are included. No raw videos, previews, exports, credentials/password hashes or runtime logs. If the credentials are lost, provision a fresh password via `backend.admin_auth`. Backup directories, database, and restore quarantine must never be committed to Git. The admin displays the last registered copy and count; it does not continuously rehash the contents.

## CLI (run from repo root)
```
uv run python -m recorder.backup --create
uv run python -m recorder.backup --list
uv run python -m recorder.backup --restore-latest
```
The last command is a dry run, selecting the newest verified snapshot, falling back to an older valid copy when necessary.

To restore after a real incident, STOP ALL services (API, admin, recorder, maintenance, and processing) first. Review the chosen backup timestamp: newer orders may not be present. Run `uv run python -m recorder.backup --restore-latest --apply`. Previous database, sidecar files and operational settings are preserved in `storage/restore-previous-*` for reconciliation. A failed/interrupted restore blocks database initialization until recovery is completed. The system also refuses to silently initialize an empty database when recognized backup copies exist. Never restore automatically over potentially newer commercial records; the operator authorizes the actual overwrite. If the original disk is lost, configure the backup path on the replacement system first. Restore does not recreate missing video files; reconciliation of pending/ready orders may be needed.

Safe recovery drill (a separate temporary directory, not live data):
```
RESTORE_TEST=$(mktemp -d)
ARENA_BACKUP_DIR="$PWD/storage/backups" uv run python -m recorder.backup --storage "$RESTORE_TEST" --restore-latest --apply
ls -l "$RESTORE_TEST/database" "$RESTORE_TEST/config"
```
The original database is untouched. The copy contains private order data, so keep it private and delete the test directory when no longer needed.

The backup runs as part of `uv run python -m recorder.maintenance --scheduled --apply` and requires the service to remain running. Automated system boot/service provisioning is a later deployment task. Test with synthetic orders only at this stage.
