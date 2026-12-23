# Pilot admission limits and overnight benchmark

Single local API process only. Existing per-peer/global rate limits, body size/deadline, preview cache and single-preview lock remain. New concurrent limits: 12 write requests, 8 checkout writes, 8 order reads, in addition to existing 32 API, 4 catalog/preview and 8 media slots. These are not DDoS protection: shared client IPs, cheap-read floods, socket exhaustion and slow readers still need production reverse proxy/network controls. Use --no-proxy-headers unless explicitly configuring a trusted proxy.

SQLite admission uses BEGIN IMMEDIATE: at most 300 pending orders (reclaim expired simulated orders if needed) and 32 paid/processing simulated orders. Existing checkout retries remain valid at capacity. Admission failures return 503 with Retry-After. Existing orders are not discarded. Real provider events must be persisted/reconciled even under load; simulated payment cap must NOT reject actual payment notifications. Status index added idempotently at initialization. Pilot limits require calibration.

## Overnight synthetic benchmark

Use normal arena user, tmux, AC power, open lid and clear vents. Stop other benchmark/customer services. Six hours at 4 Mbps per camera requires about 50 GiB estimated space plus 30 GiB reserve (not a quota). Check `df -h storage`, `sensors`, and `systemd-inhibit --what=sleep:idle --mode=block true` before unattended run.

```
sudo docker compose up -d --pull never mediamtx
set -o pipefail
ARENA_VIDEO_ENCODER=vaapi-strict ARENA_VAAPI_DEVICE=/dev/dri/renderD128 \
ARENA_VAAPI_QP=24 ARENA_VAAPI_PREVIEW_QP=26 ARENA_VIDEO_CONCURRENCY=2 ARENA_STREAM_COPY=aligned \
systemd-inhibit --what=sleep:idle --mode=block --why='Arena Replay synthetic benchmark' \
uv run --locked python -m recorder.benchmark --minutes 360 --size 1920x1080 --fps 30 \
 --bitrate-mbps 4 --segment-seconds 60 --clip-seconds 30 --job-interval 90 \
 --sample-seconds 5 --reserve-gib 30 --full-hour 2>&1 | tee "$HOME/arena-benchmark-night.log"
```

Reports include requested encoder/concurrency and available coretemp measurements. Sampled CPU temperature >=95 C or crossing disk reserve stops run for review. Missing sensor means no thermal cutoff from this monitor. Non-recording samples after warmup flag report for review. Strict VAAPI disallows CPU fallback for transcoding; aligned stream-copy may avoid encoding. No GPU utilization measurement, physical cameras, production network/payment, daily maintenance or saturation benchmark. Preserve reports before deleting synthetic media.
