# Full-hour purchase validation

Local development only. Keep simulated payments disabled in production.

Generate an hour of synthetic test recordings without RTSP:

```sh
uv run python -m recorder.demo_hour --court court01 --date 2026-11-29 --hour 18
```

The command creates 60 one-minute MPEG-TS segments with a manifest in a new session directory. It uses a repeated 160x120 test pattern, not actual camera footage. It rejects a time overlapping an existing recording. Run only with the recorder stopped, in a local development environment. Keep the session until its test orders have been validated.

Start the backend with `ARENA_TEST_PAYMENTS=1 uv run python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000` and the frontend with `npm run dev` in `frontend/`. In mobile view, choose court 01, 29/11/2026, 18:00–19:00. Buy the full hour, simulate payment, download `hora-completa.mp4` and check its duration (3600 seconds). The delivery format for a full hour is a single MP4 by design.

Checkout history no longer automatically opens a previous order on page load. A new non-empty selection returns to checkout, except during a request in flight; previous orders remain saved and accessible via the history button. Verify both behaviors manually in mobile view.

The automated tests verify the synthetic catalog, full-hour order price, rejection after removing a segment, and the timeline's handling of continuous coverage. Full-hour encoding time at the production resolution and bitrate remains to be benchmarked on the arena hardware. No payment, scheduling, retention or price policy is changed by this patch.
