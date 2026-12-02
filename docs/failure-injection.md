# Failure injection — before hardware

Run from the repository root on Linux:

```bash
uv run python -m pytest -q tests/test_failure_injection.py -rx
```

The tests use pytest temporary directories, a private temporary backup directory,
CPU encoding, and test payments only. No real camera, real payment or production
storage is used. The disk-full condition is injected as ENOSPC; the actual disk
is not filled. The worker interruption uses an actual child process terminated
with SIGKILL while a partial fixture is being written; restart produces a real
small MP4 using FFmpeg. The camera supervisor test kills a stand-in capture
process, not a real RTSP connection. Neither is a hardware load test.

Expected: eight passes (one requires FFmpeg/FFprobe), no expected failures.

## Recoverable cleanup

After checking the manifest, retention cutoff, last modification time and order
holds, maintenance atomically renames an eligible recording session into
`recordings/<court>/<day>/.deleting/<session>` on the same filesystem. It
fsyncs the parent directories before starting deletion. Neither the catalog
nor the admin's manifest glob sees the staged session. The next maintenance
run resumes deletion from this reserved namespace even if the segment or
manifest was removed before interruption. The database must still be readable;
unknown entries, symlinks and mounted subdirectories are not removed. Never
manually move files into `.deleting`: it means deletion has already been
approved. Existing incomplete sessions outside that namespace are not repaired
or deleted automatically.

The same daily maintenance plan also reclaims private video work directories
(`exports/orders/job-*`, `previews/api/api-preview-*`, `previews/api/preview-*`)
with the exact tempfile name format, only if the exclusive storage lock is
held and all entries are at least one hour old. It skips unexpected files,
links and nested mounts. Normal recordings, purchased exports and backup/restore
stages are not included in this orphan cleanup. The one-hour grace is measured
from last modification, not a guaranteed cleanup deadline. The next eligible
maintenance window or explicitly invoked storage-manager apply performs it.
A recently orphaned encoder may still hold an open file after a parent SIGKILL;
reclaimed blocks may only become available after that process exits. This
patch does not supervise or kill orphan processes. Test coverage includes an
actual killed worker followed by a successful retry of the same order and
subsequent removal of the aged staging directory.

These are isolated Linux software tests, not sudden-power-loss, filesystem or
real camera tests. Neither their success nor the cleanup changes grant
commercial release approval.
