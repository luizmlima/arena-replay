"""Opt-in H.264 hardware encoding, with operation-level software fallback."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from typing import TypeVar
from threading import BoundedSemaphore, Lock
from contextlib import contextmanager

T = TypeVar('T')
logger = logging.getLogger(__name__)
_slots_lock = Lock()
_slots = None


@contextmanager
def video_slot():
    """Bound expensive work per process; never hold a slot across nested operations."""
    global _slots
    with _slots_lock:
        if _slots is None:
            limit = int(os.environ.get('ARENA_VIDEO_CONCURRENCY', '2'))
            if not 1 <= limit <= 8:
                raise ValueError('ARENA_VIDEO_CONCURRENCY must be between 1 and 8')
            _slots = BoundedSemaphore(limit)
        slot = _slots
    with slot:
        yield


def _qp(name: str, default: int) -> str:
    value = int(os.environ.get(name, str(default)))
    if not 0 <= value <= 51:
        raise ValueError(f'{name} must be between 0 and 51')
    return str(value)


def h264_command(args: Sequence[str], encoder: str, *, preview: bool = False) -> tuple[str, ...]:
    """Keep the established CPU command unchanged; translate only encode options."""
    if encoder == 'cpu':
        return tuple(args)
    if encoder != 'vaapi' or args[0] != 'ffmpeg' or 'libx264' not in args:
        raise ValueError('Expected a libx264 FFmpeg command and a supported encoder')
    cmd = list(args)
    filter_index = cmd.index('-vf') + 1
    cmd[filter_index] += ',format=nv12,hwupload'
    cmd[cmd.index('libx264')] = 'h264_vaapi'
    for flag in ('-preset', '-crf', '-pix_fmt', '-b:v', '-maxrate', '-bufsize'):
        if flag in cmd:
            index = cmd.index(flag)
            del cmd[index:index + 2]
    index = cmd.index('h264_vaapi') + 1
    qp = _qp('ARENA_VAAPI_PREVIEW_QP', 26) if preview else _qp('ARENA_VAAPI_QP', 24)
    cmd[index:index] = ['-rc_mode', 'CQP', '-qp', qp]
    cmd[1:1] = ['-vaapi_device', os.environ.get('ARENA_VAAPI_DEVICE', '/dev/dri/renderD128')]
    return tuple(cmd)


def with_encoder(operation: Callable[[str], T], errors: tuple[type[Exception], ...]) -> T:
    """Bound concurrent exports and retry the whole operation on CPU if needed."""
    with video_slot():
        return _with_encoder(operation, errors)


def _with_encoder(operation: Callable[[str], T], errors: tuple[type[Exception], ...]) -> T:
    mode = os.environ.get('ARENA_VIDEO_ENCODER', 'cpu').lower()
    if mode == 'cpu':
        return operation('cpu')
    if mode not in ('vaapi', 'vaapi-strict'):
        raise ValueError('ARENA_VIDEO_ENCODER must be cpu, vaapi or vaapi-strict')
    try:
        return operation('vaapi')
    except errors as exc:
        if mode == 'vaapi-strict':
            raise
        logger.warning('VAAPI export failed; retrying entire export on CPU: %s', exc)
        return operation('cpu')
