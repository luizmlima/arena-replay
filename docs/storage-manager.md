# Storage Manager v0.1 — offline retention

Run from repository root on Linux. Stop backend, recorder, demo tools and any manual catalog export before maintenance. Frontend may also be stopped. The backend lifespan and recorder/demo CLI use a shared advisory storage lock; the manager obtains an exclusive lock and refuses to run if busy. This does not protect against external programs or older versions that ignore the lock.

```sh
uv run python -m recorder.storage_manager
```

Default dry-run: prints eligible paths and estimated bytes and reports filesystem free space. To actually delete the listed classes of files, after reviewing a fresh dry-run:

```sh
uv run python -m recorder.storage_manager --apply
```

Policy: complete recording sessions whose final indexed segment ended at least 7 days ago, using UTC timestamps. Recently modified, unknown, incomplete or malformed sessions are skipped. Whole-session deletion avoids breaking CSV indices; retention may therefore exceed seven days for some segments. All pending, paid, processing, failed and ready orders with missing outputs protect overlapping sessions. Ready orders with all expected nonempty files present do not pin source recordings; purchased exports and SQLite are never deleted by this version. A missing database aborts maintenance. API-generated UUID previews older than 24 hours are eligible. Arbitrary files, temporary directories and unindexed recordings are not deleted. `--days` overrides seven days for deliberate local testing; never shorten production retention inadvertently.

Limitations: no automatic timer yet, no order expiration or purchased output expiry, no emergency disk-space deletion, no cleanup of unknown temporary files. Output presence is checked, not complete video integrity. Keep backups, review logs, and don't run alongside older processes or manual exports. Locks are advisory, assume local Linux filesystem. Next version will coordinate scheduled maintenance with live service operations.

## Update v0.2

The previous offline-only restriction is replaced by coordinated locking when all processes run the updated code. See `docs/maintenance.md` for the daily scheduler and limitations. Stop all older instances before upgrading.
