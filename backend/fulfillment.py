"""Single-server development fulfillment worker and temporary download tickets."""
import hashlib
import fcntl
from contextlib import contextmanager
import hmac
import logging
import secrets
import shutil
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import UUID

from backend.orders import OrderStore
from recorder.catalog import export_ranges, load_catalog
from recorder.storage_lock import StorageBusy, storage_lock

log = logging.getLogger(__name__)


@contextmanager
def worker_lease(storage: Path):
    """Only one fulfillment owner may recover or process jobs per storage root."""
    storage.mkdir(parents=True, exist_ok=True)
    with (storage / '.fulfillment.lock').open('a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Another fulfillment worker owns this storage; use one API worker.') from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def filenames(order: dict) -> list[str]:
    names = []
    if order['delivery'] in ('combined', 'both'):
        names.append('hora-completa.mp4' if order['mode'] == 'full_hour' else 'melhores-momentos.mp4')
    if order['delivery'] in ('individual', 'both'):
        names.extend(f'jogada-{i:02d}.mp4' for i in range(1, len(order['ranges']) + 1))
    return names


def fulfill(storage: Path, order: dict):
    ranges = [(datetime.fromisoformat(r['start']), datetime.fromisoformat(r['end'])) for r in order['ranges']]
    segments = load_catalog(storage / 'recordings', order['court'])
    root = storage / 'exports' / 'orders'
    root.mkdir(parents=True, exist_ok=True)
    target = root / str(UUID(order['id']))
    with TemporaryDirectory(prefix='job-', dir=root) as temp:
        work = Path(temp) / 'output'
        work.mkdir()
        for name in filenames(order):
            selected = [ranges[int(name[7:-4]) - 1]] if name.startswith('jogada-') else ranges
            export_ranges(segments, selected, work / name)
        # Only publish a complete set. A restarted processing job replaces its own output.
        if target.exists():
            shutil.rmtree(target)
        work.rename(target)


def worker(storage: Path, store: OrderStore, stop: Event):
    while not stop.is_set():
        try:
            with storage_lock(storage):
                order = store.claim()
                if order is not None:
                    try:
                        fulfill(storage, order)
                    except Exception:
                        log.exception('Fulfillment failed for %s', order['id'])
                        store.finish(order['id'], False)
                    else:
                        store.finish(order['id'], True)
            if order is None:
                stop.wait(0.3)
        except StorageBusy:
            stop.wait(1)
        except Exception:
            log.exception('Worker database failure')
            stop.wait(2)


class Tickets:
    def __init__(self):
        self.key = secrets.token_bytes(32)

    def signature(self, identifier: UUID, filename: str, expires: int) -> str:
        return hmac.new(self.key, f'{identifier}/{filename}/{expires}'.encode(), hashlib.sha256).hexdigest()

    def issue(self, identifier: UUID, filename: str, deadline: int | None = None) -> str:
        expires = int(time.time()) + 600
        if deadline is not None:
            expires = min(expires, deadline)
        return f'/api/downloads/{identifier}/{filename}?expires={expires}&signature={self.signature(identifier, filename, expires)}'

    def valid(self, identifier: UUID, filename: str, expires: int, signature: str) -> bool:
        return (expires >= time.time() and len(signature) == 64 and signature.isascii()
                and hmac.compare_digest(self.signature(identifier, filename, expires), signature))
