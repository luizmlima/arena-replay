# Video optimization — pilot configuration

The first VAAPI patch must already be applied. This second patch adds a shared,
process-local limit on expensive video exports and a guarded full-hour fast
path. No database, payments, recording, or frontend changes are required.

## Environment (set before starting the server or benchmark)

| Variable | Default | Pilot / notes |
|---|---|---|
| `ARENA_VIDEO_ENCODER` | `cpu` | `vaapi` retries on CPU; `vaapi-strict` fails instead for controlled benchmarks |
| `ARENA_VAAPI_DEVICE` | `/dev/dri/renderD128` | Confirm Intel vendor and permissions on the actual notebook |
| `ARENA_VAAPI_QP` | `24` | Try `25` and compare sports footage, file size and bitrate; no hard bitrate guarantee |
| `ARENA_VAAPI_PREVIEW_QP` | `26` | Preserve the measured setting |
| `ARENA_VIDEO_CONCURRENCY` | `2` | Maximum expensive video operations per Python process, 1–8; restart to change |
| `ARENA_STREAM_COPY` | `aligned` | `off` disables; `aligned` allows only full compatible segments; `hybrid` also encodes partial boundaries |

Use a single API worker for the pilot; the semaphore does not enforce a global
limit across multiple processes. It queues work by waiting for a slot, not by
creating a persistent job queue. Existing storage locks and HTTP limits remain
unchanged.

## Full-hour delivery

Only a single continuous 3600-second selection is eligible. The fast path
requires progressive H.264 at 30 FPS, no reordered frames, independent IDR
starts, matching source parameters and a consistent packet timeline. It
checks frame counts before atomically replacing the destination. If checks
fail, the existing exact export runs instead. In hybrid mode only partial
boundary segments are encoded, and the MP4 uses `avc3` (in-band SPS/PPS);
validation checks actual join samples and decodes small transition windows.
This mode is **experimental** pending GPU and target Android/iOS playback
validation. It is not the default. Cameras with B frames or changing codec
parameters may fall back to full recoding. No pre-roll outside the selected
frame interval is intentionally included.

Run `uv run python -m pytest -q` first. Then use the same saved recordings and
compare aligned / hybrid / off modes with real output validation. For a live
benchmark on the definitive machine, after confirming MediaMTX is available:

```sh
ARENA_VIDEO_ENCODER=vaapi-strict ARENA_VAAPI_DEVICE=/dev/dri/renderD128 \
ARENA_VAAPI_QP=25 ARENA_VIDEO_CONCURRENCY=2 ARENA_STREAM_COPY=hybrid \
uv run python -m recorder.benchmark --minutes 140 --size 1920x1080 \
  --fps 30 --bitrate-mbps 4 --segment-seconds 60 --clip-seconds 30 \
  --job-interval 90 --sample-seconds 5 --reserve-gib 10 --full-hour
```

Look for `Fast full-hour export succeeded` (INFO logging) or `Fast export
unavailable; using full exact encode` (WARNING) in API logs. Strict VAAPI
prevents silent CPU fallback, but does not prohibit a full VAAPI reencode
when stream copy is unsafe. The existing benchmark has two concurrent client
jobs, so an additional four-client API test is still required. Verify actual
CPU/RAM/GPU usage, recording continuity, exact hour length, mobile playback,
quality and size of sports footage, fallback, and physical storage stability.
