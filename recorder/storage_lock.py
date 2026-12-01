"""Cooperative Linux process lock for safe maintenance."""
from contextlib import contextmanager
import fcntl
from pathlib import Path


class StorageBusy(RuntimeError):
    """A cooperating process currently holds an incompatible storage lock."""


@contextmanager
def storage_lock(storage: Path, *, exclusive: bool = False):
    storage.mkdir(parents=True, exist_ok=True)
    with (storage / '.maintenance.lock').open('a') as handle:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(handle, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise StorageBusy('Storage busy: retry when active operations finish.') from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
