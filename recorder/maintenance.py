"""Daily storage maintenance; dry-run unless explicitly enabled."""
from __future__ import annotations
import argparse
import logging
import os
import signal
from datetime import UTC, date, datetime, time
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event

from recorder.continuous import ARENA_ZONE
from recorder.storage_lock import StorageBusy, storage_lock
from recorder.storage_manager import apply_plan, run

LOG = logging.getLogger(__name__)
MARKER = '.maintenance-last-success'


def eligible(now: datetime) -> bool:
    if now.utcoffset() is None:
        raise ValueError('Aware datetime required')
    return time(4) <= now.astimezone(ARENA_ZONE).time() < time(17, 45)


def daily_tick(storage: Path, now: datetime) -> str:
    """Apply at most once per local date. Busy or failed attempts never mark success."""
    if not eligible(now):
        return 'outside_window'
    storage = storage.resolve()
    today = now.astimezone(ARENA_ZONE).date()
    try:
        with storage_lock(storage, exclusive=True):
            marker = storage / MARKER
            if marker.is_symlink():
                raise ValueError('Invalid maintenance marker')
            if marker.exists():
                last = date.fromisoformat(marker.read_text().strip())
                if last >= today:
                    return 'already_done'
            items = apply_plan(storage, now, 7, True)
            # Atomic checkpoint only after successful deletion of the complete plan.
            with NamedTemporaryFile(mode='w', dir=storage, prefix='.maintenance-', delete=False) as f:
                tmp = Path(f.name)
                f.write(today.isoformat() + '\n')
                f.flush()
                os.fsync(f.fileno())
            try:
                tmp.replace(marker)
            finally:
                tmp.unlink(missing_ok=True)
            LOG.info('Daily maintenance complete: %d items', len(items))
            return 'applied'
    except StorageBusy:
        return 'busy'


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage', type=Path, default=Path('storage'))
    parser.add_argument('--scheduled', action='store_true', help='Run daily; requires explicit --apply')
    parser.add_argument('--apply', action='store_true', help='Enable daily deletion')
    args = parser.parse_args()
    if args.scheduled != args.apply:
        parser.error('Use --scheduled --apply together, or neither for immediate dry-run')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if not args.scheduled:
        try:
            items = run(args.storage)
        except Exception as exc:
            parser.exit(1, f'Maintenance check: {exc}\n')
        print(f'DRY RUN: {len(items)} items; no files deleted')
        return 0
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    LOG.info('Daily maintenance scheduled at 04:00; retries until 17:45 (America/Fortaleza)')
    last_status = None
    while not stop.is_set():
        try:
            status = daily_tick(args.storage, datetime.now(UTC))
            if status != last_status:
                LOG.info('Maintenance status: %s', status)
            last_status = status
        except Exception:
            LOG.exception('Maintenance failed; will retry')
        stop.wait(30)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
