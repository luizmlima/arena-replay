from datetime import UTC, datetime, time
from unittest.mock import Mock, patch
import argparse

import pytest

from recorder.continuous import (
    ARENA_ZONE, RecordingWindow, RecordingSupervisor, parse_wall_time,
)


def local(hour, minute=0, second=0, day=25):
    return datetime(2026, 11, day, hour, minute, second, tzinfo=ARENA_ZONE)


@pytest.mark.parametrize('hour,minute,second,expected', [
    (17, 59, 59, False), (18, 0, 0, True), (23, 59, 59, True),
    (0, 0, 0, False), (12, 0, 0, False),
])
def test_default_window(hour, minute, second, expected):
    assert RecordingWindow().includes(local(hour, minute, second)) is expected


def test_utc_converted_to_arena_time():
    assert RecordingWindow().includes(datetime(2026, 11, 26, 2, 59, tzinfo=UTC))
    assert not RecordingWindow().includes(datetime(2026, 11, 26, 3, 0, tzinfo=UTC))


def test_custom_windows():
    day = RecordingWindow(time(9), time(17))
    assert day.includes(local(9)) and not day.includes(local(17))
    overnight = RecordingWindow(time(22), time(2))
    assert overnight.includes(local(23)) and overnight.includes(local(1, day=26))
    assert not overnight.includes(local(2, day=26))


def test_invalid_window_and_time():
    with pytest.raises(ValueError):
        RecordingWindow(time(18), time(18))
    with pytest.raises(ValueError):
        RecordingWindow().includes(datetime(2026, 11, 25, 18))
    with pytest.raises(argparse.ArgumentTypeError):
        parse_wall_time('24:00')
    assert parse_wall_time('18:30') == time(18, 30)


def test_supervisor_opens_closes_and_reopens(tmp_path):
    cameras = [Mock(process=None, retry_at=9) for _ in range(4)]
    supervisor = RecordingSupervisor(cameras, tmp_path, 10, 3, RecordingWindow())
    with patch('recorder.continuous.shutdown') as stop:
        supervisor.tick(local(17, 59))
        assert all(c.tick.call_count == 0 for c in cameras)
        supervisor.tick(local(18))
        supervisor.tick(local(23, 59))
        assert all(c.tick.call_count == 2 for c in cameras)
        for c in cameras:
            c.process = Mock()
            c.retry_at = 100
        supervisor.tick(local(0, day=26))
        supervisor.tick(local(1, day=26))
        assert stop.call_count == 2  # initial closed state and closing transition
        assert all(c.tick.call_count == 2 and c.process is None and c.retry_at == 0 for c in cameras)
        supervisor.tick(local(18, day=26))
        assert all(c.tick.call_count == 3 for c in cameras)


def test_manual_mode_is_unchanged(tmp_path):
    camera = Mock()
    supervisor = RecordingSupervisor([camera], tmp_path, 60, 3)
    with patch('recorder.continuous.shutdown') as stop:
        supervisor.tick(local(3))
        supervisor.tick(local(18))
        assert camera.tick.call_count == 2
        stop.assert_not_called()
