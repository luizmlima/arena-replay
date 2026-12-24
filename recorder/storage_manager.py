"""Coordinated retention: dry-run by default; preserve unresolved paid orders and expire completed exports."""
from __future__ import annotations
import argparse
import csv
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import stat
from dataclasses import dataclass
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from recorder.continuous import COURTS
from recorder.storage_lock import storage_lock
from backend.fulfillment import filenames
from backend.orders import download_deadline, payment_deadline, expire_pending
from backend.public_security import PREVIEW_TTL_SECONDS

LOG = logging.getLogger(__name__)
SESSION_NAME = re.compile(r'\d{8}T\d{6}\.\d{6}Z-[0-9a-f]{8}')
DELETION_STAGE = '.deleting'
TEMP_GRACE = timedelta(hours=1)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def staged_recordings(day: Path) -> list[Candidate]:
    """Resume only directories moved into our private deletion namespace."""
    stage = day / DELETION_STAGE
    if not stage.exists() and not stage.is_symlink():
        return []
    if stage.is_symlink() or not stage.is_dir() or stage.is_mount():
        raise ValueError(f'Unsafe recording deletion stage: {stage}')
    result = []
    for path in sorted(stage.iterdir()):
        if not SESSION_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_dir() or path.is_mount():
            LOG.warning('Skipping unknown deletion stage entry: %s', path)
            continue
        children = list(path.iterdir())
        if any(p.is_symlink() or not p.is_file() or p.is_mount() or
               (p.name not in ('segments.csv', 'DEMO_ONLY.txt') and not re.fullmatch(r'[0-9]+\.ts', p.name))
               for p in children):
            LOG.warning('Skipping unsafe staged recording: %s', path)
            continue
        result.append(Candidate(path, 'recording_staged', sum(p.stat().st_size for p in children)))
    return result


def stage_recording(path: Path) -> Path:
    stage = path.parent / DELETION_STAGE
    stage.mkdir(exist_ok=True)
    if stage.is_symlink() or not stage.is_dir() or stage.is_mount() or path.is_mount():
        raise ValueError(f'Unsafe recording deletion stage: {stage}')
    target = stage / path.name
    if target.exists() or target.is_symlink():
        raise ValueError(f'Recording deletion target already exists: {target}')
    # Same day directory, same filesystem. Catalog only scans day/session/manifest.
    # Persist the move before deleting any segment.
    path.rename(target)
    sync_directory(stage)
    sync_directory(stage.parent)
    return target


def abandoned_work(storage: Path, now: datetime) -> list[Candidate]:
    """Only stale, private video staging trees. Caller holds exclusive storage lock."""
    cutoff = (now - TEMP_GRACE).timestamp()
    result = []
    for root, pattern in ((storage / 'exports' / 'orders', r'job-[a-z0-9_]{8}'),
                          (storage / 'previews' / 'api', r'(?:api-preview|preview)-[a-z0-9_]{8}')):
        if not root.is_dir():
            continue
        for path in sorted(root.iterdir()):
            if not re.fullmatch(pattern, path.name) or path.is_symlink() or not path.is_dir():
                continue
            try:
                size = 0
                dev = path.lstat().st_dev
                pending = [path]
                while pending:
                    entry = pending.pop()
                    info = entry.lstat()
                    if info.st_dev != dev or entry.is_mount() or info.st_mtime > cutoff:
                        raise ValueError('Active or unsafe staging entry')
                    if stat.S_ISDIR(info.st_mode):
                        if entry != path and entry.name != 'output' and not re.fullmatch(r'(?:catalog|fast-export|replay|preview)-[a-z0-9_]{8}', entry.name):
                            raise ValueError('Unknown staging directory')
                        pending.extend(entry.iterdir())
                    elif stat.S_ISREG(info.st_mode) and (entry.name == 'concat.txt' or entry.suffix == '.mp4'):
                        size += info.st_size
                    else:
                        raise ValueError('Unknown staging entry')
                result.append(Candidate(path, 'abandoned_work', size))
            except (OSError, ValueError):
                continue
    return result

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
        hold_column = 'payment_hold' if 'payment_hold' in columns else '0'
        rows = db.execute(f'SELECT id, selection, status, {ready_column}, created_at, {hold_column} FROM orders').fetchall()
    for identifier, raw, status, ready_at, created_at, hold in rows:
        deadline = download_deadline(ready_at)
        if status == 'pending_payment' and not hold and now >= payment_deadline(created_at):
            continue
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
        # Only unexpired pending orders and unresolved paid orders hold sources.
        result[court].extend(ranges)
    return result


def session_info(session: Path) -> tuple[datetime, datetime, int]:
    if session.is_symlink() or session.is_mount() or not SESSION_NAME.fullmatch(session.name):
        raise ValueError('Unknown session')
    start = datetime.strptime(session.name.rsplit('-', 1)[0], '%Y%m%dT%H%M%S.%fZ').replace(tzinfo=UTC)
    children = list(session.iterdir())
    if any(p.is_symlink() or not p.is_file() or p.is_mount() for p in children):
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
            result.extend(staged_recordings(day))
            for session in sorted(day.iterdir()):
                if session.name == DELETION_STAGE or session.is_symlink() or not session.is_dir():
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
    result.extend(abandoned_work(storage, now))
    # Only generated API previews, never arbitrary temp files.
    for path in sorted((storage / 'previews' / 'api').glob('*.mp4')):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            UUID(path.stem)
        except ValueError:
            continue
        stat = path.stat()
        if stat.st_mtime <= (now-timedelta(seconds=PREVIEW_TTL_SECONDS)).timestamp():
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
    if apply:
        # Existing DB only, no implicit recreation. Exclusive storage lock prevents
        # checkout/fulfillment from racing with the retention plan.
        path = storage.resolve() / 'database' / 'orders.sqlite3'
        with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)) as db:
            with db:
                db.execute('BEGIN IMMEDIATE')
                expired = expire_pending(db, now)
        if expired:
            LOG.info('Expired %d unpaid pilot orders; history preserved', expired)
    for item in items:
        LOG.info('%s %s %s (%d bytes)', 'DELETE' if apply else 'WOULD DELETE', item.kind, item.path, item.size)
        if apply:
            if item.kind == 'recording':
                staged = stage_recording(item.path)
                shutil.rmtree(staged)
                sync_directory(staged.parent)
            elif item.kind == 'recording_staged':
                # The previous process may have died between rename and fsync.
                sync_directory(item.path.parent)
                sync_directory(item.path.parent.parent)
                shutil.rmtree(item.path)
                sync_directory(item.path.parent)
            elif item.kind in ('export', 'abandoned_work'):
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
