# Coordinated daily storage maintenance

The retention policy is unchanged: seven days for complete recording sessions, 24 hours for API previews; unresolved orders pin source sessions and purchased exports are not removed. The scheduler runs at 04:00 America/Fortaleza (retry window until 17:45, polling every 30 seconds). It persists the last successful local date in `storage/.maintenance-last-success`. An absent database or malformed index fails safely. Only run on local Linux storage and upgrade **all** cooperating processes together.

From the repository root, restart the backend and recorder using the new code. Check the current storage without deleting anything:

```sh
uv run python -m recorder.maintenance
```

Explicitly enable daily deletion in a separate terminal:

```sh
uv run python -m recorder.maintenance --scheduled --apply
```

Outside the window the process waits, logging `outside_window`. If busy, it retries; after a successful run, it will not repeat that day. Ctrl+C stops the scheduler. No automatic start on reboot yet. The existing manual `recorder.storage_manager` command remains dry-run by default. Do not start multiple old/new versions or write directly to managed files during maintenance.

Concurrency: the API holds a shared lock through each API response, including streamed files, and the fulfillment worker holds it during claim/processing/commit. The recorder holds a shared lock for the entire active recording window and releases it only after FFmpeg shutdown. The demo and catalog CLIs also cooperate. Maintenance takes an exclusive nonblocking lock before planning and deleting. New API requests during cleanup receive HTTP 503 with Retry-After; existing operations finish before cleanup can acquire the lock. Active recording or long downloads may defer cleanup; no forced deletion. An unusually long maintenance run could delay recording startup; the 15-minute guard interval is not a hard execution deadline. Monitor logs and disk space. No pending order expiry or purchased export expiry yet; retained data can accumulate. Missing/unknown session files are not deleted. No emergency purge. Automatic start with systemd and performance/long-running tests are future deployment work.
