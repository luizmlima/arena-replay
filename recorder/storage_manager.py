"""Coordinated retention: dry-run by default; preserve unresolved paid orders and expire completed exports."""
from __future__ import annotations
import argparse
import csv
import json
import logging
import math
import re
import shutil
import sqlite3
from dataclasses import dataclass
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from recorder.continuous import COURTS
from recorder.storage_lock import storage_lock
from backend.fulfillment import filenames
from backend.orders import download_deadline

LOG = logging.getLogger(__name__)

@dataclass(frozen=True)
class Candidate:
    path: Path
    kind: str
    size: int


def aware(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError('Naive order timestamp')
    return dt.astimezone(UTC)


def protected(storage: Path, now: datetime) -> dict[str, list[tuple[datetime, datetime]]]:
    """Fail closed on missing/unreadable database or malformed unresolved orders."""
    path = storage / 'database' / 'orders.sqlite3'
    if not path.is_file() or path.is_symlink():
        raise ValueError('Order database missing; cannot verify protected recordings.')
    result = {court: [] for court in COURTS}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(orders)')}
        ready_column = 'ready_at' if 'ready_at' in columns else 'NULL'
        rows = db.execute(f'SELECT id, selection, status, {ready_column} FROM orders').fetchall()
    for identifier, raw, status, ready_at in rows:
        deadline = download_deadline(ready_at)
        if status == 'expired' or (status == 'ready' and deadline is not None and now >= deadline):
            continue
        order = json.loads(raw)
        court = order['court']
        ranges = [(aware(r['start']), aware(r['end'])) for r in order['ranges']]
        if court not in result or not ranges or any(a >= b for a,b in ranges):
            raise ValueError('Invalid order selection; retention aborted.')
        if status == 'ready':
            folder = storage / 'exports' / 'orders' / str(UUID(identifier))
            names = filenames(order)
            if not folder.is_symlink() and names and all((folder / n).is_file() and not (folder / n).is_symlink() and (folder / n).stat().st_size > 0 for n in names):
                continue
        # Pending orders are deliberately retained until a safe expiry policy exists.
        result[court].extend(ranges)
    return result


def session_info(session: Path) -> tuple[datetime, datetime, int]:
    if session.is_symlink() or not re.fullmatch(r'\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{8}', session.name):
        raise ValueError('Unknown session')
    start = datetime.strptime(session.name.rsplit('-', 1)[0], '%Y%m%dT%H%M%S.%fZ').replace(tzinfo=UTC)
    children = list(session.iterdir())
    if any(p.is_symlink() or not p.is_file() for p in children):
        raise ValueError('Unexpected session entry')
    manifest = session / 'segments.csv'
    end = 0.0
    names = set()
    with manifest.open(newline='', encoding='utf-8') as handle:
        for name, a, b in csv.reader(handle, strict=True):
            a,b = float(a),float(b)
            if not re.fullmatch(r'[0-9]+\.ts', name) or name in names or not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b):
                raise ValueError('Invalid manifest')
            names.add(name)
            end = max(end,b)
    if not names or {p.name for p in children} - {'segments.csv','DEMO_ONLY.txt'} != names:
        raise ValueError('Incomplete or unindexed session')
    if any((session / name).stat().st_size == 0 for name in names):
        raise ValueError('Empty segment')
    return start, start + timedelta(seconds=end), sum(p.stat().st_size for p in children)


def plan(storage: Path, now: datetime, days: int = 7) -> list[Candidate]:
    if now.utcoffset() is None or days < 1:
        raise ValueError('Invalid retention parameters')
    storage = storage.resolve()
    # Never follow a symlink out of the managed storage tree.
    for name in ('recordings','database','previews','exports'):
        if (storage / name).is_symlink():
            raise ValueError(f'Symlink not allowed: {name}')
    if (storage / 'previews' / 'api').is_symlink() or (storage / 'exports' / 'orders').is_symlink():
        raise ValueError('Symlink not allowed in managed storage.')
    holds = protected(storage, now)
    cutoff = now - timedelta(days=days)
    result = []
    for court in COURTS:
        court_dir = storage / 'recordings' / court
        if court_dir.is_symlink():
            continue
        for day in sorted(court_dir.glob('*')):
            if day.is_symlink() or not day.is_dir():
                continue
            for session in sorted(day.iterdir()):
                if session.is_symlink() or not session.is_dir():
                    continue
                try:
                    start,end,size = session_info(session)
                    # Avoid recently modified sessions, even with old synthetic timestamps.
                    if max(p.stat().st_mtime for p in [session, *session.iterdir()]) > (now-timedelta(hours=1)).timestamp():
                        continue
                except (ValueError, OSError, csv.Error, OverflowError):
                    LOG.warning('Skipping unverified session: %s', session)
                    continue
                if end <= cutoff and not any(start < b and a < end for a,b in holds[court]):
                    result.append(Candidate(session,'recording',size))
    result.extend(expired_exports(storage, now))
    # Only generated API previews, never arbitrary temp files.
    for path in sorted((storage / 'previews' / 'api').glob('*.mp4')):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            UUID(path.stem)
        except ValueError:
            continue
        stat = path.stat()
        if stat.st_mtime <= (now-timedelta(days=1)).timestamp():
            result.append(Candidate(path,'preview',stat.st_size))
    return result


def expired_exports(storage: Path, now: datetime) -> list[Candidate]:
    """Only complete/expired order folders with known filenames; never follow symlinks."""
    storage = storage.resolve()
    db_path = storage / 'database' / 'orders.sqlite3'
    root = storage / 'exports' / 'orders'
    if any(p.is_symlink() for p in (storage/'database', db_path, storage/'exports', root)):
        raise ValueError('Symlink not allowed in managed storage.')
    if not db_path.is_file():
        raise ValueError('Order database missing; cannot verify exports.')
    with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
        if 'ready_at' not in {row[1] for row in db.execute('PRAGMA table_info(orders)')}:
            return []  # API startup migrates legacy schema; never guess purchase dates.
        rows = db.execute("SELECT id, selection, ready_at FROM orders WHERE status IN ('ready','expired') AND ready_at IS NOT NULL").fetchall()
    result = []
    for identifier, raw, ready_at in rows:
        deadline = download_deadline(ready_at)
        if deadline is None or now < deadline:
            continue
        folder = root / str(UUID(identifier))
        if folder.is_symlink() or not folder.is_dir():
            continue
        allowed = set(filenames(json.loads(raw)))
        children = list(folder.iterdir())
        if not allowed or any(p.is_symlink() or not p.is_file() or p.name not in allowed for p in children):
            LOG.warning('Skipping unverified order folder: %s', folder)
            continue
        result.append(Candidate(folder, 'export', sum(p.stat().st_size for p in children)))
    return result


def expire_exports_tick(storage: Path, now: datetime) -> str:
    """Try frequently, but never interrupt recording, processing or active downloads."""
    storage = storage.resolve()
    if not expired_exports(storage, now):
        return 'idle'
    from recorder.storage_lock import StorageBusy
    try:
        with storage_lock(storage, exclusive=True):
            for item in expired_exports(storage, now):
                shutil.rmtree(item.path)
                LOG.info('DELETE export %s (%d bytes)', item.path, item.size)
            return 'applied'
    except StorageBusy:
        return 'busy'


def apply_plan(storage: Path, now: datetime, days: int, apply: bool) -> list[Candidate]:
    """Caller must hold the exclusive storage lock."""
    items = plan(storage, now, days)
    for item in items:
        LOG.info('%s %s %s (%d bytes)', 'DELETE' if apply else 'WOULD DELETE', item.kind, item.path, item.size)
        if apply:
            if item.kind in ('recording', 'export'):
                shutil.rmtree(item.path)
            else:
                item.path.unlink()
    return items


def run(storage: Path, *, apply: bool = False, days: int = 7, now: datetime | None = None) -> list[Candidate]:
    storage = storage.resolve()
    with storage_lock(storage, exclusive=True):
        return apply_plan(storage, now or datetime.now(UTC), days, apply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage', type=Path, default=Path('storage'))
    parser.add_argument('--days', type=int, default=7)
    parser.add_argument('--apply', action='store_true', help='Actually delete eligible files when storage is idle')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        items = run(args.storage, apply=args.apply, days=args.days)
        free = shutil.disk_usage(args.storage).free
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError) as exc:
        parser.exit(1, f'Maintenance error: {exc}\n')
    print(f"{'APPLIED' if args.apply else 'DRY RUN'}: {len(items)} items, {sum(i.size for i in items)/1e6:.2f} MB; free disk: {free/1e9:.2f} GB")

if __name__ == '__main__':
    main()
