"""Read-only, local administration. No production authentication yet."""
from __future__ import annotations

import csv
import hmac
import json
import re
import shutil
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse

from backend.orders import OrderStore, effective_status
from recorder.continuous import ARENA_ZONE, COURTS, RecordingWindow, parse_wall_time
from recorder.settings import load_settings
from recorder.health import read_health
from recorder.backup import backup_status

ASSETS = Path(__file__).resolve().parent / 'admin_ui'
STATUSES = ('pending_payment', 'paid', 'processing', 'ready', 'failed', 'expired')
SECURITY = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"}


def last_segment(root: Path, court: str) -> datetime | None:
    """Last finalized segment by filesystem mtime; not a camera heartbeat."""
    latest = None
    for manifest in (root / 'recordings' / court).glob('*/*/segments.csv'):
        if manifest.is_symlink() or manifest.parent.is_symlink() or manifest.parent.parent.is_symlink():
            continue
        try:
            with manifest.open(newline='', encoding='utf-8') as handle:
                rows = list(csv.reader(handle))
            for row in reversed(rows):
                if len(row) != 3 or not re.fullmatch(r'[0-9]+\.ts', row[0]):
                    continue
                path = manifest.parent / row[0]
                if path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                if stat.st_size <= 0:
                    continue
                value = datetime.fromtimestamp(stat.st_mtime, UTC)
                latest = value if latest is None else max(latest, value)
                break
        except (OSError, ValueError, csv.Error):
            # A manifest can be finalized while the recorder is writing another.
            continue
    return latest


def register_order_status(db, now: datetime) -> None:
    """Derive expiry without rewriting payment history or running cleanup."""
    db.create_function('effective_status', 3, lambda status, ready_at, created_at:
                       effective_status(status, ready_at, created_at, now), deterministic=True)


# An expired export still represents a simulated payment. Legacy expired orders
# without a publication timestamp cannot be assumed to have been paid.
PAID_CENTS_SQL = "CASE WHEN status IN ('paid','processing','ready','failed') OR (status='expired' AND ready_at IS NOT NULL) THEN price_cents ELSE 0 END"


def snapshot(storage: Path, store: OrderStore, limit: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    local = now.astimezone(ARENA_ZONE)
    disk = shutil.disk_usage(storage)
    settings = load_settings(storage)
    with store.connection() as db:
        db.execute('BEGIN')
        counts = {status: 0 for status in STATUSES}
        register_order_status(db, now)
        paid_cents = 0
        for row in db.execute(f'SELECT CASE WHEN payment_hold=1 THEN status ELSE effective_status(status, ready_at, created_at) END AS effective, COUNT(*) AS n, SUM({PAID_CENTS_SQL}) AS cents FROM orders GROUP BY effective'):
            counts[row['effective']] = row['n']
            paid_cents += row['cents']
        rows = db.execute('SELECT id, selection, duration_seconds, price_cents, CASE WHEN payment_hold=1 THEN status ELSE effective_status(status, ready_at, created_at) END AS status, created_at '
                          'FROM orders ORDER BY created_at DESC, id DESC LIMIT ?', (limit,)).fetchall()
        orders = []
        for row in rows:
            selection = json.loads(row['selection'])
            orders.append({'id': row['id'], 'court': selection['court'], 'mode': selection['mode'],
                           'delivery': selection['delivery'], 'duration_seconds': row['duration_seconds'],
                           'price_cents': row['price_cents'], 'status': row['status'], 'created_at': row['created_at']})
    cameras = []
    states = read_health(storage, now)
    for court in COURTS:
        last = last_segment(storage, court)
        age = (now - last).total_seconds() if last else None
        cameras.append({'court': court, 'last_segment_at': last.astimezone(ARENA_ZONE).isoformat() if last else None,
                        'status': states[court],
                        'recent_segment': age is not None and 0 <= age <= 120})
    marker = storage / '.maintenance-last-success'
    last_maintenance = None
    if not marker.is_symlink():
        try:
            last_maintenance = datetime.strptime(marker.read_text().strip(), '%Y-%m-%d').date().isoformat()
        except (OSError, ValueError):
            pass
    return {'as_of': local.isoformat(), 'orders': orders, 'counts': counts,
            'simulated_paid_cents': paid_cents,
            'disk': {'total_bytes': disk.total, 'used_bytes': disk.used, 'free_bytes': disk.free},
            'cameras': cameras, 'last_maintenance': last_maintenance, 'backup': backup_status(storage),
            'defaults': settings.payload() | {'within_recording_window': RecordingWindow(parse_wall_time(settings.start), parse_wall_time(settings.end)).includes(now)}}


