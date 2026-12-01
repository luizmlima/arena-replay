"""Cooperative Linux process lock for offline maintenance."""
from contextlib import contextmanager
import fcntl
from pathlib import Path


@contextmanager
def storage_lock(storage: Path, *, exclusive: bool = False):
    storage.mkdir(parents=True, exist_ok=True)
    with (storage / '.maintenance.lock').open('a') as handle:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(handle, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Storage busy: stop backend, recorder and other maintenance first.') from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
