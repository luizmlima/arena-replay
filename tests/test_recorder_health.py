from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
import signal

from backend.admin import snapshot
from backend.orders import OrderStore
from recorder.continuous import Camera, RecordingSupervisor, RecordingWindow, ARENA_ZONE
from recorder.health import COURTS, HEARTBEAT, publish, read_health
from test_admin import admin, login


def test_heartbeat_fresh_and_stale(tmp_path):
    now = datetime.now(UTC)
    states = dict(zip(COURTS, ['recording', 'reconnecting', 'stalled', 'outside_window']))
    publish(tmp_path, states, now)
    assert read_health(tmp_path, now + timedelta(seconds=5)) == states
    assert set(read_health(tmp_path, now + timedelta(seconds=21)).values()) == {'offline'}
    assert set(read_health(tmp_path, now - timedelta(seconds=1)).values()) == {'offline'}


def test_stopped_and_missing_heartbeat(tmp_path):
    now = datetime.now(UTC)
    assert set(read_health(tmp_path, now).values()) == {'offline'}
    publish(tmp_path, dict.fromkeys(COURTS, 'recording'), now, running=False)
    assert set(read_health(tmp_path, now).values()) == {'offline'}
    (tmp_path / HEARTBEAT).write_text('{broken')
    assert set(read_health(tmp_path, now).values()) == {'offline'}


def test_manifest_progress_and_stall_recovery(tmp_path):
    camera = Camera('court01', 'rtsp://localhost/court01')
    first, second = Mock(), Mock()
    first.poll.return_value = None
    second.poll.return_value = None
    with patch('recorder.continuous.subprocess.Popen', side_effect=[first, second]), patch('recorder.continuous.time.monotonic') as clock:
        clock.return_value = 0
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'connecting'
        clock.return_value = 10
        (camera.session / 'segments.csv').write_text('000000.ts,0,10\n')
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'recording'
        clock.return_value = 44
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'recording'
        clock.return_value = 45
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'stalled'
        first.send_signal.assert_called_once_with(signal.SIGINT)
        clock.return_value = 50
        camera.tick(tmp_path, 10, 3)
        first.kill.assert_called_once()
        first.poll.return_value = -9
        clock.return_value = 51
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'reconnecting'
        clock.return_value = 54
        camera.tick(tmp_path, 10, 3)
        assert camera.process is second
        (camera.session / 'segments.csv').write_text('000000.ts,0,10\n')
        clock.return_value = 64
        camera.tick(tmp_path, 10, 3)
        assert camera.state == 'recording'


def test_stalled_camera_does_not_stop_other_camera(tmp_path):
    cameras = [Camera(c, 'rtsp://localhost/'+c) for c in COURTS]
    supervisor = RecordingSupervisor(cameras, tmp_path, 10, 3)
    processes = [Mock() for c in cameras]
    for proc in processes:
        proc.poll.return_value = None
    with patch('recorder.continuous.subprocess.Popen', side_effect=processes), patch('recorder.continuous.time.monotonic') as clock:
        clock.return_value = 0
        supervisor.tick(datetime.now(UTC))
        for camera in cameras[1:]:
            (camera.session / 'segments.csv').write_text('000000.ts,0,10\n')
        clock.return_value = 35
        supervisor.tick(datetime.now(UTC))
        assert cameras[0].state == 'stalled'
        for camera, proc in zip(cameras[1:], processes[1:]):
            assert camera.state == 'recording'
            proc.send_signal.assert_not_called()
            proc.kill.assert_not_called()


def test_closed_window_not_failure(tmp_path):
    camera = Camera('court01', 'rtsp://localhost/court01')
    supervisor = RecordingSupervisor([camera], tmp_path, 10, 3, RecordingWindow())
    supervisor.tick(datetime(2026, 12, 1, 12, tzinfo=ARENA_ZONE))
    assert camera.state == 'outside_window'
    assert camera.process is None


def test_old_segment_is_not_live_status(tmp_path):
    now = datetime.now(UTC)
    store = OrderStore(tmp_path/'database'/'orders.sqlite3')
    folder = tmp_path/'recordings'/'court01'/'day'/'session'
    folder.mkdir(parents=True)
    (folder/'000000.ts').write_bytes(b'x')
    (folder/'segments.csv').write_text('000000.ts,0,10\n')
    d = snapshot(tmp_path, store, 30, now+timedelta(seconds=1))
    assert d['cameras'][0]['recent_segment']
    assert d['cameras'][0]['status'] == 'offline'


def test_admin_status_requires_auth(tmp_path):
    c = admin(tmp_path)
    publish(tmp_path, dict.fromkeys(COURTS, 'recording'), datetime.now(UTC))
    assert c.get('/api/admin/overview').status_code == 401
    assert login(c).status_code == 200
    response = c.get('/api/admin/overview')
    assert response.status_code == 200
    assert all(camera['status'] == 'recording' for camera in response.json()['cameras'])
