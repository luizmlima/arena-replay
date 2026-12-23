"""Offline readiness diagnostics. Never restores, deletes or repairs data."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import UTC, datetime
import json
from pathlib import Path
import shutil
import sqlite3
from uuid import UUID

from backend.fulfillment import filenames
from backend.orders import download_deadline, effective_status
from backend.public_security import private_file
from recorder.backup import DB, RESTORE_MARKER, candidates, check_database, verify_snapshot
from recorder.settings import load_settings
from recorder.storage_lock import storage_lock


def inspect(storage: Path) -> dict:
    storage = storage.resolve(strict=True)
    if not storage.is_dir():
        raise ValueError('Storage must be a directory')
    checks = []

    def report(name, status, **details):
        checks.append({'check': name, 'status': status, **details})

    with storage_lock(storage):
        db_path = storage / 'database' / DB
        if (storage / RESTORE_MARKER).exists():
            report('restore', 'fail', reason='Interrupted restore; stop services and recover offline.')
        else:
            report('restore', 'ok')
        try:
            if db_path.parent.is_symlink():
                raise ValueError('Invalid database directory')
            check_database(db_path)
            report('database_integrity', 'ok')
            now = datetime.now(UTC)
            counts = {}
            missing = 0
            with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro', uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                for row in db.execute('SELECT id, selection, status, ready_at, created_at FROM orders'):
                    status = effective_status(row['status'], row['ready_at'], row['created_at'], now)
                    deadline = download_deadline(row['ready_at'])
                    counts[status] = counts.get(status, 0) + 1
                    if status == 'ready':
                        names = filenames(json.loads(row['selection']))
                        folder = storage / 'exports' / 'orders' / str(UUID(row['id']))
                        if not deadline or not names or not all(private_file(storage, folder / n) and (folder / n).stat().st_size > 0 for n in names):
                            missing += 1
            report('purchased_files', 'fail' if missing else 'ok', missing_or_invalid_orders=missing, counts=counts)
            if counts.get('pending_payment') or counts.get('failed'):
                report('retention_holds', 'warn', pending=counts.get('pending_payment',0), failed=counts.get('failed',0), reason='Pending orders hold recordings until 04:00; failed paid orders require review. Real payment reconciliation is not implemented.')
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            report('database_read', 'fail', reason='Database unavailable or incompatible; no automatic repair attempted.')
        try:
            settings = load_settings(storage)
            report('operational_settings', 'ok', start=settings.start, end=settings.end, maintenance=settings.maintenance)
        except (OSError, ValueError, TypeError, KeyError):
            report('operational_settings', 'fail')
        try:
            folders = candidates(storage)
            valid = []
            invalid = 0
            for folder in folders:
                try:
                    valid.append(verify_snapshot(folder))
                except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                    invalid += 1
            report('verified_backups', 'warn' if invalid or not valid else 'ok', valid=len(valid), invalid=invalid, latest=max(valid).isoformat() if valid else None)
        except (OSError, ValueError):
            report('verified_backups', 'fail')
        disk = shutil.disk_usage(storage)
        used = round(100 * disk.used / disk.total, 2)
        report('storage_capacity', 'fail' if used >= 90 else 'warn' if used >= 80 else 'ok', used_percent=used, free_bytes=disk.free)
    return {'status': 'fail' if any(c['status']=='fail' for c in checks) else 'warn' if any(c['status']=='warn' for c in checks) else 'ok', 'checks': checks}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--storage', type=Path, default=Path('storage'))
    args = parser.parse_args()
    try:
        result = inspect(args.storage)
    except (OSError, ValueError, RuntimeError):
        result = {'status':'fail','checks':[{'check':'storage_access','status':'fail','reason':'Storage missing, invalid or busy.'}]}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result['status'] == 'fail')


if __name__ == '__main__':
    raise SystemExit(main())
