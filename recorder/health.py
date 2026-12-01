"""Atomic recorder heartbeat; contains operational state only, never RTSP URLs."""
from __future__ import annotations
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

HEARTBEAT = '.recorder-health.json'
STALE_SECONDS = 20
COURTS = tuple(f'court{i:02d}' for i in range(1, 5))
STATES = {'recording', 'connecting', 'reconnecting', 'stalled', 'outside_window', 'storage_busy', 'offline'}


def publish(storage: Path, states: dict[str, str], now: datetime, *, running: bool = True) -> None:
    payload = {'updated_at': now.astimezone(UTC).isoformat(), 'running': running,
               'cameras': {court: states.get(court, 'offline') for court in COURTS}}
    storage.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.recorder-health-', suffix='.tmp', dir=storage)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle)
        os.replace(name, storage / HEARTBEAT)
    finally:
        Path(name).unlink(missing_ok=True)


def read_health(storage: Path, now: datetime) -> dict[str, str]:
    offline = dict.fromkeys(COURTS, 'offline')
    try:
        path = storage / HEARTBEAT
        if path.is_symlink():
            return offline
        data = json.loads(path.read_text(encoding='utf-8'))
        timestamp = datetime.fromisoformat(data['updated_at'])
        age = (now - timestamp).total_seconds()
        if not 0 <= age <= STALE_SECONDS or data['running'] is not True:
            return offline
        return {c: data['cameras'][c] if data['cameras'][c] in STATES else 'offline' for c in COURTS}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return offline
