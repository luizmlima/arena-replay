#!/usr/bin/env bash
# Read-only diagnostics. No credentials, order tokens, or media paths printed.
set -u
cd /home/arena/Documents/arena-replay || exit 1
for unit in arena-replay.target arena-api.service arena-admin.service arena-recorder.service arena-maintenance.service docker.service; do
    printf '%s: ' "$unit"
    systemctl is-active "$unit" || true
done
printf '\n=== Local API ===\n'
curl -fsS --max-time 5 http://127.0.0.1:8000/api/health || true
printf '\n=== Storage ===\n'
df -h storage storage/recordings 2>/dev/null || df -h storage
printf '\n=== Memory ===\n'
free -h
printf '\n=== Recorder state ===\n'
.venv/bin/python -c 'from recorder.health import read_health; from pathlib import Path; from datetime import datetime, UTC; print(read_health(Path("storage"), datetime.now(UTC)))'
printf '\n=== Failed units ===\n'
systemctl --failed --no-pager
