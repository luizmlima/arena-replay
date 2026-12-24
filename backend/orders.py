"""Persistent, local-only checkout records. No payment or fulfillment in v0.1."""
from __future__ import annotations

import hashlib
import fcntl
import hmac
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo


DOWNLOAD_WINDOW = timedelta(hours=2)
PAYMENT_ZONE = ZoneInfo('America/Fortaleza')
PAYMENT_CUTOFF = time(4)
# Pilot admission limits, not provider-side payment limits.
MAX_PENDING_ORDERS = 300
MAX_TEST_PAID_QUEUE = 32


def payment_deadline(created_at: str) -> datetime:
    """Next 04:00 local time, strictly after order creation."""
    value = datetime.fromisoformat(created_at)
    if value.utcoffset() is None:
        raise ValueError('Invalid order timestamp')
    local = value.astimezone(PAYMENT_ZONE)
    cutoff = datetime.combine(local.date(), PAYMENT_CUTOFF, PAYMENT_ZONE)
    if local >= cutoff:
        cutoff += timedelta(days=1)
    return cutoff.astimezone(UTC)


def effective_status(status: str, ready_at: str | None, created_at: str, now: datetime, payment_hold: bool = False) -> str:
    if status == 'pending_payment' and not payment_hold and now >= payment_deadline(created_at):
        return 'expired'
    if status == 'ready':
        deadline = download_deadline(ready_at)
        if deadline is not None and now >= deadline:
            return 'expired'
    return status


def expire_pending(db: sqlite3.Connection, now: datetime) -> int:
    """Pilot only: no real payment provider exists yet. Caller serializes writes.

    Production integration must reconcile provider state before releasing holds.
    """
    columns = {row[1] for row in db.execute('PRAGMA table_info(orders)')}
    hold = ' AND payment_hold=0' if 'payment_hold' in columns else ''
    rows = db.execute("SELECT id, created_at FROM orders WHERE status='pending_payment'" + hold).fetchall()
    ids = [(row[0],) for row in rows if now >= payment_deadline(row[1])]
    db.executemany("UPDATE orders SET status='expired' WHERE id=? AND status='pending_payment'", ids)
    return len(ids)



def download_deadline(ready_at: str | None) -> datetime | None:
    if ready_at is None:
        return None
    value = datetime.fromisoformat(ready_at)
    if value.utcoffset() is None:
        raise ValueError('Invalid ready timestamp')
    return value + DOWNLOAD_WINDOW


class OrderConflict(ValueError):
    """The checkout token has already been used for another selection."""


class OrderCapacity(RuntimeError):
    """Temporary admission limit; an existing checkout remains retryable."""


class OrderStore:
    def __init__(self, path: Path):
        self.path = path
        if path.name == 'orders.sqlite3' and path.parent.name == 'database':
            from recorder.backup import candidates, RESTORE_MARKER
            if (path.parent.parent/RESTORE_MARKER).exists():
                raise ValueError('Interrupted database restore. Complete recovery before starting.')
            if not path.exists() and candidates(path.parent.parent):
                raise ValueError('Database missing but backups exist. Stop services and restore a verified backup before starting.')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix('.init.lock').open('a') as guard, self.connection(create=True) as db:
            fcntl.flock(guard, fcntl.LOCK_EX)
            if db.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'wal':
                db.execute('PRAGMA journal_mode=WAL')
            db.execute('''CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL UNIQUE,
                selection TEXT NOT NULL,
                duration_seconds REAL NOT NULL CHECK(duration_seconds > 0),
                price_cents INTEGER NOT NULL CHECK(price_cents > 0),
                currency TEXT NOT NULL CHECK(currency = 'BRL'),
                status TEXT NOT NULL CHECK(status IN (
                    'pending_payment', 'paid', 'processing', 'ready', 'failed', 'expired'
                )),
                created_at TEXT NOT NULL,
                ready_at TEXT,
                payment_hold INTEGER NOT NULL DEFAULT 0 CHECK(payment_hold IN (0,1))
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS orders_status_idx ON orders(status)')
            if 'ready_at' not in {row['name'] for row in db.execute('PRAGMA table_info(orders)')}:
                db.execute('BEGIN IMMEDIATE')
                db.execute('ALTER TABLE orders ADD COLUMN ready_at TEXT')
                # Legacy completed orders lack a publication timestamp. Give them one
                # migration window rather than immediately invalidating paid purchases.
                db.execute("UPDATE orders SET ready_at=? WHERE status='ready'", (datetime.now(UTC).isoformat(),))

            if 'payment_hold' not in {row['name'] for row in db.execute('PRAGMA table_info(orders)')}:
                db.execute('ALTER TABLE orders ADD COLUMN payment_hold INTEGER NOT NULL DEFAULT 0 CHECK(payment_hold IN (0,1))')

    @contextmanager
    def connection(self, *, create=False):
        # Only the explicit initialization path may create a database. Runtime
        # connections must fail closed if the file was lost/unmounted.
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise ValueError('Invalid database path')
        if self.path.name == 'orders.sqlite3' and self.path.parent.name == 'database':
            from recorder.backup import RESTORE_MARKER
            if (self.path.parent.parent / RESTORE_MARKER).exists():
                raise ValueError('Interrupted database restore. Complete recovery before starting.')
        mode = 'rwc' if create else 'rw'
        db = sqlite3.connect(self.path.absolute().as_uri() + '?mode=' + mode, uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def digest(token: UUID) -> str:
        return hashlib.sha256(token.bytes).hexdigest()

    @staticmethod
    def canonical(selection: dict) -> str:
        return json.dumps(selection, sort_keys=True, separators=(',', ':'))

    @staticmethod
    def public(row: sqlite3.Row, *, now: datetime | None = None) -> dict:
        deadline = download_deadline(row['ready_at'])
        status = effective_status(row['status'], row['ready_at'], row['created_at'], now or datetime.now(UTC), bool(row['payment_hold']))
        return {
            'id': row['id'], **json.loads(row['selection']),
            'duration_seconds': row['duration_seconds'], 'price_cents': row['price_cents'],
            'currency': row['currency'], 'status': status,
            'created_at': row['created_at'],
            'payment_expires_at': payment_deadline(row['created_at']).isoformat(),
            'download_expires_at': deadline.isoformat() if deadline else None,
        }

    def existing(self, token: UUID, selection: dict) -> dict | None:
        with self.connection() as db:
            row = db.execute('SELECT * FROM orders WHERE token_hash = ?', (self.digest(token),)).fetchone()
        if row is None:
            return None
        if row['selection'] != self.canonical(selection):
            raise OrderConflict('Checkout token already used for another selection.')
        return self.public(row)

    def create(self, token: UUID, selection: dict, quote: dict) -> dict:
        digest = self.digest(token)
        payload = self.canonical(selection)
        with self.connection() as db:
            # Serialize competing checkout writes and reuse an existing order on retries.
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM orders WHERE token_hash = ?', (digest,)).fetchone()
            if row is not None:
                if row['selection'] != payload:
                    raise OrderConflict('Checkout token already used for another selection.')
                return self.public(row)
            pending = db.execute("SELECT COUNT(*) FROM orders WHERE status='pending_payment'").fetchone()[0]
            if pending >= MAX_PENDING_ORDERS:
                # Reclaim expired pilot checkouts before rejecting new ones.
                pending -= expire_pending(db, datetime.now(UTC))
                if pending >= MAX_PENDING_ORDERS:
                    raise OrderCapacity('Too many pending orders. Please retry later.')
            identifier = str(uuid4())
            db.execute('''INSERT INTO orders
                (id, token_hash, selection, duration_seconds, price_cents, currency, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending_payment', ?)''', (
                identifier, digest, payload, quote['duration_seconds'], quote['price_cents'],
                quote['currency'], datetime.now(UTC).isoformat(),
            ))
            return self.public(db.execute('SELECT * FROM orders WHERE id = ?', (identifier,)).fetchone())

    def get(self, identifier: UUID, token: UUID) -> dict | None:
        with self.connection() as db:
            row = db.execute('SELECT * FROM orders WHERE id = ?', (str(identifier),)).fetchone()
        if row is None or not hmac.compare_digest(row['token_hash'], self.digest(token)):
            return None
        return self.public(row)

    def mark_test_paid(self, identifier: UUID, token: UUID) -> dict | None:
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM orders WHERE id = ?', (str(identifier),)).fetchone()
            if row is None or not hmac.compare_digest(row['token_hash'], self.digest(token)):
                return None
            if row['status'] == 'pending_payment' and not row['payment_hold']:
                status = effective_status(row['status'], row['ready_at'], row['created_at'], datetime.now(UTC))
                if status == 'pending_payment':
                    queued = db.execute("SELECT COUNT(*) FROM orders WHERE status IN ('paid','processing')").fetchone()[0]
                    if queued >= MAX_TEST_PAID_QUEUE:
                        raise OrderCapacity('Test fulfillment queue full. Please retry later.')
                db.execute('UPDATE orders SET status=? WHERE id=?', ('paid' if status == 'pending_payment' else 'expired', str(identifier)))
            return self.public(db.execute('SELECT * FROM orders WHERE id=?', (str(identifier),)).fetchone())

    def recover_interrupted(self):
        with self.connection() as db:
            db.execute("UPDATE orders SET status='paid' WHERE status='processing'")

    def claim(self) -> dict | None:
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM orders WHERE status='paid' ORDER BY created_at, id LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE orders SET status='processing' WHERE id=?", (row['id'],))
            return self.public(row) | {'status': 'processing'}

    def finish(self, identifier: str, success: bool):
        with self.connection() as db:
            db.execute("UPDATE orders SET status=?, ready_at=? WHERE id=? AND status='processing'",
                       ('ready' if success else 'failed', datetime.now(UTC).isoformat() if success else None, identifier))

    def ready(self, identifier: UUID) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM orders WHERE id=? AND status='ready'", (str(identifier),)).fetchone()
        order = self.public(row) if row is not None else None
        return order if order and order['status'] == 'ready' and order['download_expires_at'] else None
