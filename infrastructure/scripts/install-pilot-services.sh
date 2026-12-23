#!/usr/bin/env bash
# Dell only, after benchmark. Install definitions; no service is enabled or started.
set -euo pipefail
repo=/home/arena/Documents/arena-replay
cd "$repo"
[[ $(id -un) == arena ]] || { echo 'Run as arena, not root.' >&2; exit 1; }
if pgrep -f 'python.*-m recorder[.]benchmark' >/dev/null; then
    echo 'Benchmark is running; aborting installation.' >&2; exit 1
fi
[[ -x .venv/bin/python && -f frontend/dist/index.html && -d frontend/dist/assets ]] || {
    echo 'Run uv sync --locked and build the frontend first.' >&2; exit 1;
}
[[ ! -L storage ]] || { echo 'Unexpected storage symlink.' >&2; exit 1; }
mkdir -p storage
sudo install -d -m 0755 /etc/arena-replay
if ! sudo test -e /etc/arena-replay/pilot.env; then
    sudo install -m 0600 infrastructure/systemd/pilot.env.example /etc/arena-replay/pilot.env
fi
for name in arena-replay.target arena-api.service arena-admin.service arena-recorder.service arena-maintenance.service; do
    sudo install -m 0644 "infrastructure/systemd/$name" "/etc/systemd/system/$name"
done
sudo systemctl daemon-reload
sudo systemd-analyze verify /etc/systemd/system/arena-replay.target /etc/systemd/system/arena-{api,admin,recorder,maintenance}.service
printf '\nDefinitions installed. Nothing enabled or started. Follow docs/operational-pilot.md.\n'
