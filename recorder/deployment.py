"""Optional production/pilot storage guards; no disk changes or mounting here."""
from pathlib import Path
import os
import shutil


class StorageUnavailable(RuntimeError):
    pass


def require_recordings_mount(storage: Path) -> None:
    """Fail closed if an explicitly configured external recording volume disappears."""
    expected = os.environ.get('ARENA_RECORDINGS_MOUNT_ID', '')
    if not expected:
        return
    root = storage / 'recordings'
    marker = root / '.arena-recordings-id'
    try:
        if (root.is_symlink() or not root.is_mount() or marker.is_symlink()
                or not marker.is_file() or marker.read_text().strip() != expected):
            raise StorageUnavailable('Expected recordings volume is not mounted or does not match its identity.')
    except OSError as exc:
        raise StorageUnavailable('Expected recordings volume is inaccessible.') from exc


def require_recording_capacity(storage: Path) -> None:
    require_recordings_mount(storage)
    # Optional, deployment-specific recording reserve. Maintenance may still run.
    reserve = int(os.environ.get('ARENA_RECORDING_RESERVE_GIB', '0'))
    if reserve < 0:
        raise ValueError('Recording reserve cannot be negative')
    if reserve and shutil.disk_usage(storage / 'recordings').free < reserve * 1024**3:
        raise StorageUnavailable('Recording volume is below its configured free-space reserve.')
