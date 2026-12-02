"""Persistent, local-only checkout records. No payment or fulfillment in v0.1."""
from __future__ import annotations

import hashlib
import fcntl
import hmac
import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4


DOWNLOAD_WINDOW = timedelta(hours=2)


def download_deadline(ready_at: str | None) -> datetime | None:
    if ready_at is None:
        return None
    value = datetime.fromisoformat(ready_at)
    if value.utcoffset() is None:
        raise ValueError('Invalid ready timestamp')
    return value + DOWNLOAD_WINDOW


class OrderConflict(ValueError):
    """The checkout token has already been used for another selection."""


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
                ready_at TEXT
            )''')
            if 'ready_at' not in {row['name'] for row in db.execute('PRAGMA table_info(orders)')}:
                db.execute('BEGIN IMMEDIATE')
                db.execute('ALTER TABLE orders ADD COLUMN ready_at TEXT')
                # Legacy completed orders lack a publication timestamp. Give them one
                # migration window rather than immediately invalidating paid purchases.
                db.execute("UPDATE orders SET ready_at=? WHERE status='ready'", (datetime.now(UTC).isoformat(),))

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
        status = row['status']
        if status == 'ready' and deadline is not None and (now or datetime.now(UTC)) >= deadline:
            status = 'expired'
        return {
            'id': row['id'], **json.loads(row['selection']),
            'duration_seconds': row['duration_seconds'], 'price_cents': row['price_cents'],
            'currency': row['currency'], 'status': status,
            'created_at': row['created_at'],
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
            if row['status'] == 'pending_payment':
                db.execute("UPDATE orders SET status='paid' WHERE id=?", (str(identifier),))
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
