# Continuous recorder v0.1

From the repository root, with MediaMTX and the camera simulator running:

```sh
uv run python -m recorder.continuous --segment-seconds 10
```

Ctrl+C stops all four recorder processes. The default segment target is 60 seconds.
Each camera has a separate FFmpeg process. RTSP/TCP uses a five-second socket
I/O timeout. Exited processes retry after three seconds. The capture copies
H.264 without encoding, discards audio, and writes MPEG-TS segments. Actual
segment boundaries depend on keyframes.

Layout: `storage/recordings/court01/YYYY-MM-DD/UTC-session-id/000000.ts`.
The date directory is the local date at connection start, not the date of every
frame. Unique session directories prevent overwrites on reconnect. The CSV
manifest records media-relative segment intervals, not exact wall-clock times.
The final segment may be shorter, and an abrupt interruption can truncate it.

The recorder remains a local prototype. Storage limits, retention and public
serving are not implemented in this module. The separate catalog provides
approximate wall-clock indexing and cross-segment exports. Run only one
instance and stop it when done. Never serve the storage directory directly.

Tests: `uv run python -m pytest tests/test_continuous_recorder.py -v`.

## Scheduled recording (v0.2)

The manual command above is unchanged. To run the daily scheduler:

```sh
uv run python -m recorder.continuous --scheduled
```

The default window is 18:00 inclusive to 00:00 exclusive in America/Fortaleza,
regardless of the operating system's timezone. The process stays running outside
that window, starts all four recorders when it opens, and gracefully stops them
when it closes. It resumes automatically the next day while the process remains
running. Custom windows are supported with `--start HH:MM --end HH:MM` (including
windows crossing midnight); equal endpoints are rejected.

Inspect the current state without starting FFmpeg or modifying files:

```sh
uv run python -m recorder.continuous --check-schedule
```

Tests use injected clock values to cover the transition at midnight without
waiting for it in real time. Run only one recorder instance. Boot-time service
installation, disk space guards, retention and protection of purchased recording
sources remain separate tasks. Clock boundaries are supervisor decisions, not
frame-exact timestamps: connection delays, keyframes and graceful FFmpeg shutdown
can shift the actual first/last captured frame. This is not a production SLA.
