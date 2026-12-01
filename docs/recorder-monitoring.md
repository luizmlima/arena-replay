# Recorder monitoring v0.1

The recorder writes an atomic operational heartbeat under `storage/.recorder-health.json` every two seconds. The heartbeat has no credentials, RTSP addresses or order data. The admin overview consumes it; absent, stopped, malformed or older than 20 seconds means recorder offline. The panel updates camera cards every 10 seconds while visible, without resetting forms or order filters. The last segment date remains historical context, not proof of a live connection.

States: connecting, recording (manifest has advanced), reconnecting, stalled, outside_window, storage_busy, offline. Recording means finalized-segment progress, not a continuous image-quality or packet-level check. With default 60-second segments, a process that stops producing finalized segments for 135 seconds is restarted; with 10-second test segments the limit is 35 seconds. SIGINT is followed by a kill if still alive after five seconds, then the normal retry interval. Other camera processes continue independently. An exclusive per-storage-root recorder lock prevents two supervisors from overwriting the heartbeat. Clean shutdown marks the recorder offline; abrupt termination becomes stale. Existing RTSP timeout and retry remain in place.

## Local validation

Stop existing recorder and private admin server before unpacking. From the project root run `uv run python -m pytest -q` (124 tests expected). Keep the admin bound to loopback:

    uv run python -m uvicorn backend.admin_server:app --host 127.0.0.1 --port 8001 --no-proxy-headers

Start MediaMTX, then the existing simulator, then `uv run python -m recorder.continuous --segment-seconds 10` in a separate terminal. Open the private admin page. Within the first completed segment and polling interval, all four cards should report recording. Stop the simulator only; wait for reconnecting or stalled; restart the simulator and verify recording returns. The existing simulator stops all four streams together, so the independent-camera fault path is covered by the automated test, not this manual demonstration. Stop the recorder, verify offline, then run `uv run python -m recorder.continuous --scheduled --start 08:00 --end 12:00 --segment-seconds 10` when the local time is outside that range to verify outside_window (use another closed window if needed). Stop it afterwards. Command-line overrides do not change persisted settings.

Monitoring is private and password-authenticated. No new dependency or database migration. The player frontend is unchanged. OS-level service restart, external alerts, performance testing on actual cameras and production network configuration are not yet implemented. The recorder heartbeat is not a proof of video integrity. Monitor polling uses the existing authenticated overview; it should be profiled against a full seven-day archive.
