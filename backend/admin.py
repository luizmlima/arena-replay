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

from backend.orders import OrderStore
from recorder.continuous import ARENA_ZONE, COURTS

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


def snapshot(storage: Path, store: OrderStore, limit: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    local = now.astimezone(ARENA_ZONE)
    disk = shutil.disk_usage(storage)
    with store.connection() as db:
        db.execute('BEGIN')
        counts = {status: 0 for status in STATUSES}
        amounts = {status: 0 for status in STATUSES}
        for row in db.execute('SELECT status, COUNT(*) AS n, SUM(price_cents) AS cents FROM orders GROUP BY status'):
            counts[row['status']] = row['n']
            amounts[row['status']] = row['cents']
        rows = db.execute('SELECT id, selection, duration_seconds, price_cents, status, created_at '
                          'FROM orders ORDER BY created_at DESC, id DESC LIMIT ?', (limit,)).fetchall()
        orders = []
        for row in rows:
            selection = json.loads(row['selection'])
            orders.append({'id': row['id'], 'court': selection['court'], 'mode': selection['mode'],
                           'delivery': selection['delivery'], 'duration_seconds': row['duration_seconds'],
                           'price_cents': row['price_cents'], 'status': row['status'], 'created_at': row['created_at']})
    cameras = []
    for court in COURTS:
        last = last_segment(storage, court)
        age = (now - last).total_seconds() if last else None
        cameras.append({'court': court, 'last_segment_at': last.astimezone(ARENA_ZONE).isoformat() if last else None,
                        'recent_segment': age is not None and 0 <= age <= 120})
    marker = storage / '.maintenance-last-success'
    last_maintenance = None
    if not marker.is_symlink():
        try:
            last_maintenance = datetime.strptime(marker.read_text().strip(), '%Y-%m-%d').date().isoformat()
        except (OSError, ValueError):
            pass
    return {'as_of': local.isoformat(), 'orders': orders, 'counts': counts,
            'simulated_paid_cents': sum(amounts[s] for s in ('paid', 'processing', 'ready', 'failed')),
            'disk': {'total_bytes': disk.total, 'used_bytes': disk.used, 'free_bytes': disk.free},
            'cameras': cameras, 'last_maintenance': last_maintenance,
            'defaults': {'start': '18:00', 'end': '00:00', 'retention_days': 7, 'maintenance': '04:00',
                         'within_recording_window': local.time() >= time(18)}}


def register_admin(app: FastAPI, storage: Path, order_store: Callable[[], OrderStore], password: str | None) -> None:
    # Explicit opt-in; never use a default password. Do not expose beyond loopback.
    enabled = bool(password and len(password) >= 16)

    def require_admin(authorization: str | None):
        if not enabled:
            raise HTTPException(404, 'Admin disabled', headers={'Cache-Control': 'no-store'})
        if not authorization or not hmac.compare_digest(authorization.encode('utf-8'), ('Bearer ' + password).encode('utf-8')):
            raise HTTPException(401, 'Invalid admin credentials', headers={'Cache-Control': 'no-store'})

    def asset(name: str, media_type: str):
        if not enabled:
            raise HTTPException(404, 'Admin disabled')
        return FileResponse(ASSETS / name, media_type=media_type, headers=SECURITY)

    @app.get('/admin', include_in_schema=False)
    def admin_page():
        return asset('index.html', 'text/html')

    @app.get('/admin/app.js', include_in_schema=False)
    def admin_script():
        return asset('app.js', 'text/javascript')

    @app.get('/admin/style.css', include_in_schema=False)
    def admin_style():
        return asset('style.css', 'text/css')

    @app.get('/api/admin/overview', include_in_schema=False)
    def overview(authorization: str | None = Header(default=None), limit: int = Query(30, ge=1, le=100)):
        require_admin(authorization)
        return JSONResponse(snapshot(storage, order_store(), limit), headers=SECURITY)
