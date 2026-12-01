"""Private SQLite snapshots and explicit, verified offline recovery."""
from __future__ import annotations
import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import mkdtemp
from uuid import uuid4

from recorder.settings import Settings, load_settings, settings_path
from recorder.storage_lock import storage_lock

DB = 'orders.sqlite3'
CONFIG = 'operations.json'
RESTORE_MARKER = '.restore-in-progress'
PATTERN = re.compile(r'(?:daily-\d{4}-\d{2}-\d{2}|manual-\d{8}T\d{6}Z-[a-f0-9]{8})')


def backup_root(storage: Path) -> Path:
    configured = os.environ.get('ARENA_BACKUP_DIR')
    return Path(configured).expanduser().absolute() if configured else storage / 'backups'


def candidates(storage: Path):
    root = backup_root(storage)
    if root.is_symlink():
        raise ValueError('Invalid backup directory')
    if not root.exists():
        return []
    return [p for p in root.iterdir() if PATTERN.fullmatch(p.name) and p.is_dir() and not p.is_symlink()]


def digest(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def sync(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_database(path: Path):
    if not path.is_file() or path.is_symlink():
        raise ValueError('Order database missing or invalid')
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('SQLite integrity check failed')
        db.execute('SELECT id, token_hash, selection, duration_seconds, price_cents, currency, status, created_at FROM orders LIMIT 1').fetchall()


def verify_snapshot(folder: Path):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('Invalid snapshot directory')
    for name in (DB, CONFIG, 'manifest.json'):
        if (folder/name).is_symlink() or not (folder/name).is_file():
            raise ValueError('Invalid snapshot file')
    manifest = json.loads((folder/'manifest.json').read_text())
    if not isinstance(manifest, dict) or manifest.get('version') != 1 or not isinstance(manifest.get('sha256'), dict) or set(manifest['sha256']) != {DB, CONFIG}:
        raise ValueError('Invalid manifest')
    created = datetime.fromisoformat(manifest['created_at'])
    if created.utcoffset() is None:
        raise ValueError('Invalid snapshot timestamp')
    for name in (DB, CONFIG):
        if digest(folder/name) != manifest['sha256'][name]:
            raise ValueError('Backup checksum mismatch')
    check_database(folder/DB)
    data = json.loads((folder/CONFIG).read_text())
    if not isinstance(data,dict) or set(data) != {'start','end','maintenance'}:
        raise ValueError('Invalid saved settings')
    Settings(**data)
    return created


def verified_snapshots(storage):
    valid = []
    for folder in candidates(storage):
        try:
            valid.append((verify_snapshot(folder), folder))
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            continue
    return sorted(valid, key=lambda item: (item[0], item[1].name), reverse=True)


def snapshot_locked(storage: Path, now: datetime, day=None) -> Path:
    """Caller holds exclusive storage lock. SQLite backup includes committed WAL data."""
    source = storage/'database'/DB
    if not source.is_file() or source.is_symlink() or source.parent.is_symlink():
        raise ValueError('Order database missing; cannot create backup.')
    if (storage/RESTORE_MARKER).exists():
        raise ValueError('Interrupted restore; complete recovery first')
    settings = load_settings(storage)
    root = backup_root(storage)
    if root.is_symlink() or root.resolve() == storage.resolve() or any(root.resolve().is_relative_to((storage/x).resolve()) for x in ('recordings','previews','exports','database','config')):
        raise ValueError('Unsafe backup directory')
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if root.stat().st_mode & 0o077:
        raise ValueError('Backup directory must be private (chmod 700)')
    name = f'daily-{day.isoformat()}' if day else f'manual-{now.astimezone(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}'
    final = root/name
    if final.exists() or final.is_symlink():
        verify_snapshot(final)
        return final
    stage = Path(mkdtemp(prefix='.partial-', dir=root))
    try:
        dest = stage/DB
        dest.touch(mode=0o600)
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro', uri=True, timeout=5)) as src, closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
            dst.execute('PRAGMA journal_mode=DELETE')
        (stage/CONFIG).write_text(json.dumps(asdict(settings)))
        (stage/CONFIG).chmod(0o600)
        (stage/'manifest.json').write_text(json.dumps({'version':1,'created_at':now.astimezone(UTC).isoformat(),'sha256':{n:digest(stage/n) for n in (DB,CONFIG)}}))
        (stage/'manifest.json').chmod(0o600)
        verify_snapshot(stage)
        for n in (DB, CONFIG, 'manifest.json'):
            sync(stage/n)
        sync(stage)
        stage.rename(final)
        sync(root)
        # Keep 14 verified daily snapshots; manual snapshots are never pruned.
        daily = sorted((p for p in candidates(storage) if p.name.startswith('daily-')), reverse=True)
        if len(daily)>14:
            for old in daily[14:]:
                try:
                    verify_snapshot(old)
                    if all(p.name in {DB, CONFIG, 'manifest.json'} for p in old.iterdir()):
                        shutil.rmtree(old)
                except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                    pass
        return final
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def backup_status(storage: Path):
    """Cheap inventory of snapshots; full checksum verification runs at backup/restore."""
    try:
        copies = []
        for folder in candidates(storage):
            try:
                manifest = folder/'manifest.json'
                if manifest.is_symlink():
                    continue
                created = datetime.fromisoformat(json.loads(manifest.read_text())['created_at'])
                if created.utcoffset() is not None:
                    copies.append(created)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return {'count':len(copies),'last_created_at':max(copies).isoformat() if copies else None,'available':True}
    except (OSError, ValueError):
        return {'count':0,'last_created_at':None,'available':False}


def create_snapshot(storage: Path):
    with storage_lock(storage, exclusive=True):
        return snapshot_locked(storage, datetime.now(UTC))


def restore_latest(storage: Path, *, apply=False):
    """Choose newest intact snapshot, never replace live data without explicit approval."""
    with storage_lock(storage, exclusive=True):
        valid = verified_snapshots(storage)
        if not valid:
            raise ValueError('No verified backup available')
        _, source = valid[0]
        if not apply:
            return source, None
        # Both services and the recorder/maintenance must be stopped by operator.
        db_dir = storage/'database'; cfg_dir = storage/'config'
        for d in (db_dir, cfg_dir):
            if d.is_symlink():
                raise ValueError('Invalid restore directory')
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        quarantine = Path(mkdtemp(prefix='restore-previous-', dir=storage))
        stage = Path(mkdtemp(prefix='.restore-stage-', dir=storage))
        paths = [db_dir/DB, db_dir/(DB+'-wal'), db_dir/(DB+'-shm'), db_dir/(DB+'-journal'), settings_path(storage)]
        marker = storage/RESTORE_MARKER
        if marker.is_symlink():
            raise ValueError('Invalid restore marker')
        marker.write_text(str(quarantine.name)+'\n'); marker.chmod(0o600); sync(marker); sync(storage)
        moved = []; installed = []
        try:
            for n in (DB,CONFIG):
                shutil.copyfile(source/n,stage/n); (stage/n).chmod(0o600); sync(stage/n)
            if any(digest(stage/n)!=digest(source/n) for n in (DB,CONFIG)):
                raise ValueError('Restore copy failed verification')
            for p in paths:
                if p.is_symlink():
                    raise ValueError('Invalid live restore path')
                if p.exists():
                    q=quarantine/p.name; p.rename(q); moved.append((p,q))
            for n,dest in ((DB,db_dir/DB),(CONFIG,settings_path(storage))):
                (stage/n).rename(dest); installed.append(dest)
            check_database(db_dir/DB); load_settings(storage)
            sync(db_dir); sync(cfg_dir); sync(quarantine); sync(storage)
            marker.unlink(); sync(storage)
        except BaseException:
            for dest in installed:
                dest.unlink(missing_ok=True)
            for p,q in reversed(moved):
                q.rename(p)
            # Keep marker after any failed restore: do not reopen possibly damaged data.
            raise
        finally:
            shutil.rmtree(stage)
        return source, quarantine


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage',type=Path,default=Path('storage'))
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--create',action='store_true')
    group.add_argument('--list',action='store_true')
    group.add_argument('--restore-latest',action='store_true')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    if args.apply and not args.restore_latest:
        parser.error('--apply requires --restore-latest')
    storage=args.storage.resolve()
    try:
        if args.create:
            print('Backup verified:',create_snapshot(storage))
        elif args.list:
            valid = verified_snapshots(storage)
            for stamp, folder in valid:
                print(stamp.isoformat(),folder.name,'OK')
            rejected = len(candidates(storage)) - len(valid)
            if rejected:
                print(f'{rejected} invalid snapshot(s); excluded from automatic selection.')
            if not valid:
                print('No verified backups available.')
        else:
            source, previous=restore_latest(storage,apply=args.apply)
            print('Selected verified backup:',source)
            print('Previous files preserved at: '+str(previous) if previous else 'DRY RUN: nothing restored. Stop all services before --apply.')
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1,f'Backup error: {exc}\n')
    return 0


if __name__=='__main__':
    raise SystemExit(main())
